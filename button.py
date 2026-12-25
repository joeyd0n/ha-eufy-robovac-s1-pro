from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import EntityCategory, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
import asyncio
import logging

from .const import CONF_COORDINATOR, CONF_DISCOVERED_DEVICES, CONF_MAP, CONF_STATION, DOMAIN, FIND_ROBOT_DPS, MAINTENANCE_ITEMS, RobovacDPs
from .coordinators import EufyTuyaDataUpdateCoordinator
from .mixins import GROUP_ROOMS, CoordinatorTuyaDeviceUniqueIDMixin, group_device_info
from .station import Station, StationEntity

logger = logging.getLogger(__name__)

# S1 Pro Command definitions for DPS 152
S1_PRO_COMMANDS = {
    "start": "AA==",        # Start cleaning
    "cleaning": "AggO",     # Cleaning / Resume
    "pause": "AggN",        # Pause
    "return": "AggG",       # Return to dock
}

# Base station buttons: key, name, icon, action
STATION_BUTTONS = (
    ("wash_mop", "Wash Mop", "mdi:water-sync", {"go_selfcleaning": True}),
    ("dry_mop", "Dry Mop", "mdi:hair-dryer", {"go_dry": True}),
    ("stop_drying", "Stop Drying", "mdi:hair-dryer-outline", {"go_dry": False}),
    ("empty_dust_bin", "Empty Dust Bin", "mdi:delete-empty", {"go_collect_dust": True}),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_devices: AddEntitiesCallback,
) -> None:
    discovered_devices = hass.data[DOMAIN][config_entry.entry_id][CONF_DISCOVERED_DEVICES]

    devices = []

    for device_id, props in discovered_devices.items():
        coordinator = props[CONF_COORDINATOR]
        
        # Add vacuum control buttons (always add these)
        devices.append(StartCleaningButton(coordinator=coordinator))
        devices.append(PauseButton(coordinator=coordinator))
        devices.append(ResumeButton(coordinator=coordinator))
        devices.append(ReturnToDockButton(coordinator=coordinator))
        
        devices.append(FindRobotButton(coordinator=coordinator))
        devices.extend(StationButton(props[CONF_STATION], *button) for button in STATION_BUTTONS)

        # Only add maintenance reset buttons if the reset DPS is available
        if coordinator.data and RobovacDPs.ROBOVAC_REPLACE_DPS_ID_115 in coordinator.data:
            for maintenance_item in MAINTENANCE_ITEMS:
                # Also check if the status DPS for this maintenance item exists
                if maintenance_item.status_dp in coordinator.data:
                    devices.append(
                        MaintenanceResetButton(
                            name=maintenance_item.name,
                            icon=maintenance_item.icon,
                            dp_value_to_set=maintenance_item.reset_dp_value,
                            coordinator=coordinator,
                        )
                    )

        _add_room_buttons(config_entry, props[CONF_MAP], async_add_devices)

    if devices:
        return async_add_devices(devices)


def _add_room_buttons(config_entry: ConfigEntry, robot_map, async_add_devices: AddEntitiesCallback) -> None:
    """Add a button for each room as the vacuum reports them."""
    added = set()

    @callback
    def add_new_rooms() -> None:
        new = {(robot_map.map_id, room_id) for room_id in robot_map.rooms} - added
        if new:
            added.update(new)
            async_add_devices(CleanRoomButton(robot_map, *key) for key in sorted(new))

    config_entry.async_on_unload(robot_map.async_add_listener(add_new_rooms))
    add_new_rooms()


class VacuumControlButton(CoordinatorEntity, ButtonEntity):
    """Base class for vacuum control buttons."""
    
    @property
    def device_info(self) -> DeviceInfo:
        """Return device info."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.tuya_client.device_id)},
            manufacturer="Eufy",
            name="Eufy RoboVac S1 Pro",
            model="RoboVac S1 Pro (T2080)",
        )
    


class StartCleaningButton(VacuumControlButton):
    """Button to start a new cleaning session."""
    
    _attr_name = "Start Cleaning"
    _attr_icon = "mdi:play"
    
    def __init__(self, coordinator: EufyTuyaDataUpdateCoordinator) -> None:
        super().__init__(coordinator=coordinator)
        self._attr_unique_id = f"{coordinator.tuya_client.device_id}_start_cleaning"
    
    async def async_press(self) -> None:
        """Start a new cleaning session."""
        logger.info("Start Cleaning button pressed")
        
        # Send start command
        await self.coordinator.async_set_dps({"152": S1_PRO_COMMANDS["start"]})
        await asyncio.sleep(0.5)
        
        # Set mode to smart cleaning
        await self.coordinator.async_set_dps({"5": "smart"})
        await asyncio.sleep(1.0)
        
        # Send cleaning command to confirm
        await self.coordinator.async_set_dps({"152": S1_PRO_COMMANDS["cleaning"]})
        await asyncio.sleep(0.5)
        
        # Refresh state
        await self.coordinator.async_request_refresh()
        
        logger.info("Start cleaning command sent successfully")


class PauseButton(VacuumControlButton):
    """Button to pause the vacuum."""
    
    _attr_name = "Pause"
    _attr_icon = "mdi:pause"
    
    def __init__(self, coordinator: EufyTuyaDataUpdateCoordinator) -> None:
        super().__init__(coordinator=coordinator)
        self._attr_unique_id = f"{coordinator.tuya_client.device_id}_pause"
    
    async def async_press(self) -> None:
        """Pause the vacuum."""
        logger.info("Pause button pressed")
        
        # Send pause command
        await self.coordinator.async_set_dps({"152": S1_PRO_COMMANDS["pause"]})
        await asyncio.sleep(0.3)
        
        # Set mode to pause
        await self.coordinator.async_set_dps({"5": "pause"})
        await asyncio.sleep(0.5)
        
        # Refresh state
        await self.coordinator.async_request_refresh()
        
        logger.info("Pause command sent successfully")


class ResumeButton(VacuumControlButton):
    """Button to resume cleaning from pause."""
    
    _attr_name = "Resume"
    _attr_icon = "mdi:play-pause"
    
    def __init__(self, coordinator: EufyTuyaDataUpdateCoordinator) -> None:
        super().__init__(coordinator=coordinator)
        self._attr_unique_id = f"{coordinator.tuya_client.device_id}_resume"
    
    async def async_press(self) -> None:
        """Resume cleaning from pause."""
        logger.info("Resume button pressed")
        
        # Send cleaning/resume command
        await self.coordinator.async_set_dps({"152": S1_PRO_COMMANDS["cleaning"]})
        await asyncio.sleep(0.3)
        
        # Set mode to smart cleaning
        await self.coordinator.async_set_dps({"5": "smart"})
        await asyncio.sleep(0.5)
        
        # Refresh state
        await self.coordinator.async_request_refresh()
        
        logger.info("Resume command sent successfully")


class ReturnToDockButton(VacuumControlButton):
    """Button to send vacuum back to dock."""
    
    _attr_name = "Return to Dock"
    _attr_icon = "mdi:home-import-outline"
    
    def __init__(self, coordinator: EufyTuyaDataUpdateCoordinator) -> None:
        super().__init__(coordinator=coordinator)
        self._attr_unique_id = f"{coordinator.tuya_client.device_id}_return_dock"
    
    async def async_press(self) -> None:
        """Send vacuum back to dock."""
        logger.info("Return to Dock button pressed")
        
        # Send return command
        await self.coordinator.async_set_dps({"152": S1_PRO_COMMANDS["return"]})
        await asyncio.sleep(0.3)
        
        # Set mode to charge
        await self.coordinator.async_set_dps({"5": "charge"})
        await asyncio.sleep(0.5)
        
        # Refresh state
        await self.coordinator.async_request_refresh()
        
        logger.info("Return to dock command sent successfully")


class FindRobotButton(VacuumControlButton):
    """Button that makes the vacuum play a sound."""

    _attr_name = "Find Robot"
    _attr_icon = "mdi:map-marker-radius"

    def __init__(self, coordinator: EufyTuyaDataUpdateCoordinator) -> None:
        super().__init__(coordinator=coordinator)
        self._attr_unique_id = f"{coordinator.tuya_client.device_id}_find_robot"

    async def async_press(self) -> None:
        await self.coordinator.async_set_dps({FIND_ROBOT_DPS: True})


class CleanRoomButton(VacuumControlButton):
    """Button to clean one room."""

    _attr_icon = "mdi:broom"

    def __init__(self, robot_map, map_id: int, room_id: int) -> None:
        super().__init__(coordinator=robot_map.coordinator)
        self._map = robot_map
        self._map_id = map_id
        self._room_id = room_id
        self._attr_name = f"Clean {robot_map.rooms[room_id]}"
        self._attr_unique_id = f"{robot_map.coordinator.tuya_client.device_id}_clean_room_{map_id}_{room_id}"

    @property
    def device_info(self) -> DeviceInfo:
        return group_device_info(self.coordinator.tuya_client.device_id, GROUP_ROOMS)

    @property
    def available(self) -> bool:
        """Only while this room is on the map in use."""
        return super().available and self._map.map_id == self._map_id and self._room_id in self._map.rooms

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._map.async_add_listener(self._on_map_update))

    @callback
    def _on_map_update(self) -> None:
        if self.available:
            self._attr_name = f"Clean {self._map.rooms[self._room_id]}"
        self.async_write_ha_state()

    async def async_press(self) -> None:
        await self._map.async_clean_rooms([self._room_id])


class StationButton(StationEntity, ButtonEntity):
    """Button to start or stop something at the base station."""

    def __init__(self, station: Station, key: str, name: str, icon: str, action: dict[str, bool]) -> None:
        super().__init__(station, key, name, icon)
        self._action = action

    async def async_press(self) -> None:
        await self.station.async_action(**self._action)


class MaintenanceResetButton(CoordinatorTuyaDeviceUniqueIDMixin, CoordinatorEntity, ButtonEntity):
    _attr_entity_category = EntityCategory.CONFIG

    maintenance_item_name: str
    dp_value_to_set: str

    def __init__(
        self,
        name: str,
        icon: str,
        dp_value_to_set,
        coordinator: EufyTuyaDataUpdateCoordinator,
    ) -> None:
        self.maintenance_item_name = name
        self._attr_icon = icon
        self.dp_value_to_set = dp_value_to_set

        super().__init__(coordinator=coordinator)

    @property
    def name(self) -> str:
        return f"{self.maintenance_item_name} reset"

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return super().available and RobovacDPs.ROBOVAC_REPLACE_DPS_ID_115 in self.coordinator.data

    async def async_press(self) -> None:
        await self.coordinator.async_set_dps({RobovacDPs.ROBOVAC_REPLACE_DPS_ID_115: self.dp_value_to_set})
