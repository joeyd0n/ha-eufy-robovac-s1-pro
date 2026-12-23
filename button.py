from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
import asyncio
import logging
import time

from .const import CONF_COORDINATOR, CONF_DISCOVERED_DEVICES, DOMAIN, MAINTENANCE_ITEMS, RobovacDPs
from .coordinators import EufyTuyaDataUpdateCoordinator
from .mixins import CoordinatorTuyaDeviceUniqueIDMixin

logger = logging.getLogger(__name__)

# S1 Pro Command definitions for DPS 152
S1_PRO_COMMANDS = {
    "start": "AA==",        # Start cleaning
    "cleaning": "AggO",     # Cleaning / Resume
    "pause": "AggN",        # Pause
    "return": "AggG",       # Return to dock
}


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

    if devices:
        return async_add_devices(devices)


class VacuumControlButton(CoordinatorEntity, ButtonEntity):
    """Base class for vacuum control buttons."""
    
    AVAILABILITY_GRACE_PERIOD = 90
    
    def __init__(self, coordinator: EufyTuyaDataUpdateCoordinator) -> None:
        super().__init__(coordinator=coordinator)
        self._last_valid_time = time.time()
    
    @property
    def device_info(self) -> DeviceInfo:
        """Return device info."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.tuya_client.device_id)},
            manufacturer="Eufy",
            name="Eufy RoboVac S1 Pro",
            model="RoboVac S1 Pro (T2080)",
        )
    
    @property
    def available(self) -> bool:
        """Return if entity is available."""
        if self.coordinator.data is not None:
            self._last_valid_time = time.time()
            return True
        
        time_since_valid = time.time() - self._last_valid_time
        return time_since_valid < self.AVAILABILITY_GRACE_PERIOD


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
        
        try:
            # Send start command
            await self.coordinator.tuya_client.async_set({"152": S1_PRO_COMMANDS["start"]})
            await asyncio.sleep(0.5)
            
            # Set mode to smart cleaning
            await self.coordinator.tuya_client.async_set({"5": "smart"})
            await asyncio.sleep(1.0)
            
            # Send cleaning command to confirm
            await self.coordinator.tuya_client.async_set({"152": S1_PRO_COMMANDS["cleaning"]})
            await asyncio.sleep(0.5)
            
            # Refresh state
            await self.coordinator.async_request_refresh()
            
            logger.info("Start cleaning command sent successfully")
        except Exception as e:
            logger.error(f"Failed to start cleaning: {e}")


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
        
        try:
            # Send pause command
            await self.coordinator.tuya_client.async_set({"152": S1_PRO_COMMANDS["pause"]})
            await asyncio.sleep(0.3)
            
            # Set mode to pause
            await self.coordinator.tuya_client.async_set({"5": "pause"})
            await asyncio.sleep(0.5)
            
            # Refresh state
            await self.coordinator.async_request_refresh()
            
            logger.info("Pause command sent successfully")
        except Exception as e:
            logger.error(f"Failed to pause: {e}")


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
        
        try:
            # Send cleaning/resume command
            await self.coordinator.tuya_client.async_set({"152": S1_PRO_COMMANDS["cleaning"]})
            await asyncio.sleep(0.3)
            
            # Set mode to smart cleaning
            await self.coordinator.tuya_client.async_set({"5": "smart"})
            await asyncio.sleep(0.5)
            
            # Refresh state
            await self.coordinator.async_request_refresh()
            
            logger.info("Resume command sent successfully")
        except Exception as e:
            logger.error(f"Failed to resume: {e}")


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
        
        try:
            # Send return command
            await self.coordinator.tuya_client.async_set({"152": S1_PRO_COMMANDS["return"]})
            await asyncio.sleep(0.3)
            
            # Set mode to charge
            await self.coordinator.tuya_client.async_set({"5": "charge"})
            await asyncio.sleep(0.5)
            
            # Refresh state
            await self.coordinator.async_request_refresh()
            
            logger.info("Return to dock command sent successfully")
        except Exception as e:
            logger.error(f"Failed to return to dock: {e}")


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
        return self.coordinator.data is not None and RobovacDPs.ROBOVAC_REPLACE_DPS_ID_115 in self.coordinator.data

    async def async_press(self) -> None:
        await self.coordinator.tuya_client.async_set({RobovacDPs.ROBOVAC_REPLACE_DPS_ID_115: self.dp_value_to_set})
