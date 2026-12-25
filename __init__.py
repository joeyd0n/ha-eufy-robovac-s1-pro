"""
Quick and dirty module to support Eufy S1 Pro.
"""

import asyncio
import logging
from datetime import timedelta

import requests
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import CONF_COORDINATOR, CONF_DISCOVERED_DEVICES, CONF_MANUAL_DEVICES, CONF_MAP, CONF_SETTINGS, CONF_STATION, DOMAIN, PLATFORMS
from .coordinators import EufyTuyaDataUpdateCoordinator
from .discovery import discover
from .eufy_local_id_grabber.clients import EufyHomeSession, TuyaAPIError, TuyaAPISession
from .mixins import MAIN_DEVICE
from .robot_map import RobotMap
from .robot_settings import RobotSettings
from .station import Station

logger = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """
    Set up Eufy Vacuum entities from a config entry.
    """

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN].setdefault(entry.entry_id, {})

    username = entry.data[CONF_EMAIL]
    password = entry.data[CONF_PASSWORD]

    client = EufyHomeSession(username, password)

    try:
        user_info = await hass.async_add_executor_job(client.get_user_info)

        tuya_session = TuyaAPISession(username=f'eh-{user_info["id"]}', country_code=user_info["phone_code"])
        homes = await hass.async_add_executor_job(tuya_session.list_homes)
        logger.debug("Found %d Tuya homes", len(homes))

        hass.data[DOMAIN][entry.entry_id][CONF_DISCOVERED_DEVICES] = {}
        # Check if manual devices are configured
        manual_devices = entry.data.get(CONF_MANUAL_DEVICES, {})
        
        if manual_devices:
            logger.debug("Using manual device configurations: %s", list(manual_devices.keys()))
            # Process manual devices
            await _setup_manual_devices(hass, entry, tuya_session, homes, manual_devices)
        else:
            logger.debug("Using automatic discovery")
            # Use automatic discovery
            await _setup_discovered_devices(hass, entry, tuya_session, homes)

        if not hass.data[DOMAIN][entry.entry_id][CONF_DISCOVERED_DEVICES]:
            raise ConfigEntryNotReady("No vacuum found on the local network")

    except ConfigEntryNotReady:
        raise
    except (requests.RequestException, TuyaAPIError) as e:
        if isinstance(e, requests.HTTPError) and e.response is not None and e.response.status_code in (400, 401, 403):
            # Most likely a wrong password: retrying could lock the account
            logger.error("Eufy refused the login (HTTP %s)", e.response.status_code)
            return False
        raise ConfigEntryNotReady(f"Could not reach the Eufy cloud: {type(e).__name__}") from e
    except Exception:
        logger.exception("Exception when trying to get initial user info and devices")
        raise
    else:
        # Forward the setup to each platform - use the correct method
        # Try the newer API first, then fallback to older methods
        try:
            # For Home Assistant 2023.8+
            await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        except AttributeError:
            # Fallback for single platform setup
            for platform in PLATFORMS:
                try:
                    hass.async_create_task(
                        hass.config_entries.async_forward_entry_setup(entry, platform)
                    )
                except Exception as e:
                    logger.error("Failed to setup platform %s: %s", platform, e)
                    # Continue with other platforms even if one fails

        for props in hass.data[DOMAIN][entry.entry_id][CONF_DISCOVERED_DEVICES].values():
            await props[CONF_MAP].async_start(entry)

        return True


def _merge_group_devices(hass: HomeAssistant, entry: ConfigEntry, device_id: str) -> None:
    """Bring back entities that versions 1.6.0 and 1.6.1 put in separate devices."""
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    old = {(DOMAIN, f"{device_id}_{group}") for group in ("map", "rooms", "station", "settings")}
    main = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, device_id)}, **MAIN_DEVICE
    )
    for device in list(dr.async_entries_for_config_entry(devices, entry.entry_id)):
        if not old & device.identifiers:
            continue
        # Removing a device also removes its entities, so move them first
        for entity in list(er.async_entries_for_device(entities, device.id, include_disabled_entities=True)):
            entities.async_update_entity(entity.entity_id, device_id=main.id)
        devices.async_remove_device(device.id)


async def _async_add_device(
    hass: HomeAssistant, entry: ConfigEntry, tuya_session: TuyaAPISession, home_id, device: dict, host: str
) -> None:
    """Connect to one vacuum and register it for the platforms."""
    device_id = device["devId"]
    local_key = device["localKey"]

    async def fetch_cloud_dps() -> dict | None:
        devices = await hass.async_add_executor_job(tuya_session.list_devices, home_id)
        return next((d.get("dps") for d in devices if d["devId"] == device_id), None)

    coordinator = EufyTuyaDataUpdateCoordinator(
        hass,
        logger=logger,
        name=DOMAIN,
        update_interval=timedelta(seconds=30),
        host=host,
        device_id=device_id,
        local_key=local_key,
        fetch_cloud_dps=fetch_cloud_dps,
    )
    await coordinator.async_seed_dps(device.get("dps"))

    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception as e:
        # Still add the device, it might come online later
        logger.warning("Could not get initial data for device %s at %s: %s", device_id, host, e)

    _merge_group_devices(hass, entry, device_id)

    station = Station(hass, coordinator)
    entry.async_on_unload(station.async_start())
    settings = RobotSettings(hass, coordinator)
    entry.async_on_unload(settings.async_start())

    hass.data[DOMAIN][entry.entry_id][CONF_DISCOVERED_DEVICES][f"{home_id}-{device_id}"] = {
        CONF_COORDINATOR: coordinator,
        CONF_MAP: RobotMap(hass, coordinator, tuya_session, host, local_key),
        CONF_STATION: station,
        CONF_SETTINGS: settings,
    }


async def _setup_manual_devices(hass: HomeAssistant, entry: ConfigEntry, tuya_session: TuyaAPISession, homes: list, manual_devices: dict) -> None:
    """Set up devices using manual IP configurations."""
    for home in homes:
        devices_for_home = await hass.async_add_executor_job(tuya_session.list_devices, home["groupId"])

        for device in devices_for_home:
            device_id = device["devId"]
            
            if device_id in manual_devices:
                manual_config = manual_devices[device_id]
                device_ip = manual_config["ip"]

                logger.debug(
                    "Setting up manual device %s at %s (device ID: %s)",
                    manual_config.get("name", "Unknown"),
                    device_ip,
                    device_id,
                )

                await _async_add_device(hass, entry, tuya_session, home["groupId"], device, device_ip)
            else:
                logger.debug("Device %s not configured for manual setup, skipping", device_id)


async def _setup_discovered_devices(hass: HomeAssistant, entry: ConfigEntry, tuya_session: TuyaAPISession, homes: list) -> None:
    """Set up devices using automatic discovery."""
    detected_devices = await discover()
    logger.debug("Detected devices on local network: %s", list(detected_devices.keys()))

    for home in homes:
        devices_for_home = await hass.async_add_executor_job(tuya_session.list_devices, home["groupId"])

        for device in devices_for_home:
            # The device entry holds the local key: never log it whole
            logger.debug("Got Tuya device %s in home group %s", device["devId"], home["groupId"])

            device_id = device["devId"]

            logger.debug("Looking for device_id '%s' in detected devices", device_id)

            # Fix KeyError: use pop with default value None
            discovered_device = detected_devices.pop(device_id, None)
            if discovered_device:
                device_ip = discovered_device["ip"]

                logger.debug(
                    "Found matching discovered device at %s for device ID %s",
                    device_ip,
                    device_id,
                )

                await _async_add_device(hass, entry, tuya_session, home["groupId"], device, device_ip)
            else:
                logger.warning(
                    "Could not find device %s on the local network. "
                    "Available devices: %s. Device may be offline or on a different network.",
                    device_id,
                    list(detected_devices.keys()) if detected_devices else "none",
                )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    # Try multiple unload methods for compatibility
    try:
        # For newer Home Assistant versions
        unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    except AttributeError:
        # Fallback for older versions
        try:
            unload_ok = all(
                await asyncio.gather(
                    *[
                        hass.config_entries.async_forward_entry_unload(entry, platform)
                        for platform in PLATFORMS
                    ]
                )
            )
        except Exception as e:
            logger.error("Error unloading platforms: %s", e)
            unload_ok = False
    
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    
    return unload_ok
