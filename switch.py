from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_COORDINATOR, BOOST_IQ_DPS, CONF_DISCOVERED_DEVICES, CONF_SETTINGS, CONF_STATION, DOMAIN, RobovacDPs
from .eufy_clean.proto.cloud.station_pb2 import AutoActionCfg, CollectDustCfg, WashCfg
from .eufy_clean.proto.cloud.undisturbed_pb2 import Undisturbed
from .mixins import GROUP_SETTINGS, GroupedNameMixin, CoordinatorTuyaDeviceUniqueIDMixin
from .robot_settings import ANTI_DROP, DO_NOT_DISTURB, RobotSettingEntity, RobotSettings
from .station import Station, StationSettingEntity


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_devices: AddEntitiesCallback,
) -> None:
    discovered_devices = hass.data[DOMAIN][config_entry.entry_id][CONF_DISCOVERED_DEVICES]

    for props in discovered_devices.values():
        _add_when_reported(config_entry, props[CONF_COORDINATOR], async_add_devices)
        station = props[CONF_STATION]
        async_add_devices([AutoMopWashingSwitch(station), AutoEmptySwitch(station)])
        settings = props[CONF_SETTINGS]
        async_add_devices([DoNotDisturbSwitch(settings), AntiDropSwitch(settings), BoostIQSwitch(props[CONF_COORDINATOR])])
        _add_optional_station_switches(hass, config_entry, station, async_add_devices)


def _add_when_reported(config_entry: ConfigEntry, coordinator, async_add_devices: AddEntitiesCallback) -> None:
    """Add the switch once the vacuum reports its value, which can be after startup."""
    added = False

    @callback
    def check() -> None:
        nonlocal added
        if not added and RobovacDPs.ROBOVAC_AUTO_RETURN_CLEAN_DPS_ID_156 in (coordinator.data or {}):
            added = True
            async_add_devices([AutoReturnCleaningSwitch(coordinator=coordinator)])

    config_entry.async_on_unload(coordinator.async_add_listener(check))
    check()


def _add_optional_station_switches(
    hass: HomeAssistant, config_entry: ConfigEntry, station: Station, async_add_devices: AddEntitiesCallback
) -> None:
    """Add switches for features not every station has.

    The station leaves these settings out while they are off, so add each one the
    first time it is on, and from then on at every startup.
    """
    waiting = [
        OptionalStationSwitch(station, "detergent", "Auto Detergent", "mdi:bottle-tonic-plus-outline"),
        OptionalStationSwitch(station, "make_disinfectant", "Auto Disinfectant", "mdi:shield-plus-outline"),
    ]
    registry = er.async_get(hass)

    @callback
    def check() -> None:
        ready = [
            switch
            for switch in waiting
            if switch.is_on or registry.async_get_entity_id("switch", DOMAIN, switch.unique_id)
        ]
        if ready:
            waiting[:] = [switch for switch in waiting if switch not in ready]
            async_add_devices(ready)

    config_entry.async_on_unload(station.coordinator.async_add_listener(check))
    check()


class StationSwitch(StationSettingEntity, SwitchEntity):
    """Base class for the base station's on/off settings."""

    _attr_entity_category = EntityCategory.CONFIG

    def _get(self, settings: AutoActionCfg) -> bool:
        raise NotImplementedError

    def _set(self, settings: AutoActionCfg, on: bool) -> None:
        raise NotImplementedError

    @property
    def is_on(self) -> bool | None:
        settings = self.station.settings
        return None if settings is None else self._get(settings)

    async def async_turn_on(self, **kwargs) -> None:
        await self.station.async_change(lambda settings: self._set(settings, True))

    async def async_turn_off(self, **kwargs) -> None:
        await self.station.async_change(lambda settings: self._set(settings, False))


class AutoMopWashingSwitch(StationSwitch):
    """Wash the mop at the station during and after a clean."""

    def __init__(self, station: Station) -> None:
        super().__init__(station, "auto_wash", "Auto Mop Washing", "mdi:water-sync", "wash")

    def _get(self, settings: AutoActionCfg) -> bool:
        return settings.wash.cfg == WashCfg.STANDARD

    def _set(self, settings: AutoActionCfg, on: bool) -> None:
        settings.wash.cfg = WashCfg.STANDARD if on else WashCfg.CLOSE


class AutoEmptySwitch(StationSwitch):
    """Empty the dust bin at the station. Stations use one of two message formats for this."""

    def __init__(self, station: Station) -> None:
        super().__init__(station, "auto_empty", "Auto Empty", "mdi:delete-restore", "collectdust_v2", "collectdust")

    def _get(self, settings: AutoActionCfg) -> bool:
        if settings.HasField("collectdust_v2"):
            return settings.collectdust_v2.sw.value
        return settings.collectdust.cfg != CollectDustCfg.CLOSE

    def _set(self, settings: AutoActionCfg, on: bool) -> None:
        if settings.HasField("collectdust_v2"):
            settings.collectdust_v2.sw.value = on
        elif on != self._get(settings):
            settings.collectdust.cfg = CollectDustCfg.ONCE if on else CollectDustCfg.CLOSE


class OptionalStationSwitch(StationSwitch):
    """An on/off setting stored directly in the settings, under its key."""

    def __init__(self, station: Station, key: str, name: str, icon: str) -> None:
        super().__init__(station, key, name, icon)
        self._key = key

    def _get(self, settings: AutoActionCfg) -> bool:
        return getattr(settings, self._key)

    def _set(self, settings: AutoActionCfg, on: bool) -> None:
        setattr(settings, self._key, on)


class DoNotDisturbSwitch(RobotSettingEntity, SwitchEntity):
    """The Do Not Disturb schedule."""

    def __init__(self, settings: RobotSettings) -> None:
        super().__init__(settings, DO_NOT_DISTURB, "do_not_disturb", "Do Not Disturb", "mdi:minus-circle-outline")

    @property
    def is_on(self) -> bool | None:
        current = self.settings.get(DO_NOT_DISTURB)
        return None if current is None else current.sw.value

    async def _async_set(self, on: bool) -> None:
        def change(settings: Undisturbed) -> None:
            settings.sw.value = on

        await self.settings.async_change_do_not_disturb(change)

    async def async_turn_on(self, **kwargs) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._async_set(False)


class AntiDropSwitch(RobotSettingEntity, SwitchEntity):
    """Use the camera to spot drops. Eufy suggests turning it off if you have threshold ramps."""

    def __init__(self, settings: RobotSettings) -> None:
        super().__init__(settings, ANTI_DROP, "anti_drop", "Visual Anti-Drop", "mdi:stairs-down")

    @property
    def is_on(self) -> bool | None:
        return self.settings.get(ANTI_DROP)

    async def async_turn_on(self, **kwargs) -> None:
        await self.settings.async_set_anti_drop(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self.settings.async_set_anti_drop(False)


class BoostIQSwitch(GroupedNameMixin, CoordinatorTuyaDeviceUniqueIDMixin, CoordinatorEntity, SwitchEntity):
    """More suction when it is needed, such as on carpet."""

    _attr_name = GROUP_SETTINGS + "BoostIQ"
    _attr_icon = "mdi:car-turbocharger"
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def available(self) -> bool:
        return super().available and self.is_on is not None

    @property
    def is_on(self) -> bool | None:
        value = (self.coordinator.data or {}).get(BOOST_IQ_DPS)
        return value if isinstance(value, bool) else None

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_set_dps({BOOST_IQ_DPS: True})

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_set_dps({BOOST_IQ_DPS: False})


class AutoReturnCleaningSwitch(GroupedNameMixin, CoordinatorTuyaDeviceUniqueIDMixin, CoordinatorEntity, SwitchEntity):

    _attr_name = GROUP_SETTINGS + "Auto-return cleaning"
    _attr_icon = "mdi:autorenew"
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return super().available and RobovacDPs.ROBOVAC_AUTO_RETURN_CLEAN_DPS_ID_156 in self.coordinator.data

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data:
            value = self.coordinator.data.get(RobovacDPs.ROBOVAC_AUTO_RETURN_CLEAN_DPS_ID_156)
            
            if isinstance(value, bool):
                return value
            elif value is not None:
                # Try to convert string values
                if str(value).lower() in ['true', '1', 'on']:
                    return True
                elif str(value).lower() in ['false', '0', 'off']:
                    return False
        return None

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_set_dps({RobovacDPs.ROBOVAC_AUTO_RETURN_CLEAN_DPS_ID_156: True})

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_set_dps({RobovacDPs.ROBOVAC_AUTO_RETURN_CLEAN_DPS_ID_156: False})
