"""Select platform for Eufy Robovac."""
import base64
import logging
from typing import Any
import asyncio
import time

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_COORDINATOR, CONF_DISCOVERED_DEVICES, DOMAIN
from .vacuum import parse_protobuf_fields

logger = logging.getLogger(__name__)

# S1 Pro Cleaning Mode definitions
CLEANING_MODES = {
    "vacuum": {
        "name": "Vacuum Only",
        "dps154": "FAoKCgASABoAIgIIAhIGCAEQASAB",
        "dps10": None
    },
    "mop_low": {
        "name": "Vacuum and Mop (Water Level: Low)",
        "dps154": "FAoKCgIIAhIAGgAiABIGCAEQASAB",
        "dps10": "low"
    },
    "mop_middle": {
        "name": "Vacuum and Mop (Water Level: Medium)",
        "dps154": "FgoMCgIIAhIAGgAiAggBEgYIARABIAE=",
        "dps10": "middle"
    },
    "mop_high": {
        "name": "Vacuum and Mop (Water Level: High)",
        "dps154": "FgoMCgIIAhIAGgAiAggCEgYIARABIAE=",
        "dps10": "high"
    }
}

# DPS 154 clean type (field 1 > field 1 > field 1)
CLEAN_TYPE_VACUUM = 0
CLEAN_TYPE_VACUUM_AND_MOP = 2
MOP_LEVELS = ("low", "middle", "high")


def _submessage(fields: dict[int, list], field_no: int) -> dict[int, list]:
    """Parse a nested protobuf message; absent or empty gives {}."""
    return parse_protobuf_fields(fields.get(field_no, [b""])[-1])


def decode_cleaning_mode(dps154: str, dps10: str | None) -> str | None:
    """Return the CLEANING_MODES key for DPS 154, or None if not one of ours.

    Decoded by field rather than compared with the exact strings above, because
    DPS 154 also carries unrelated settings and its water level can lag DPS 10.
    """
    message = parse_protobuf_fields(base64.b64decode(dps154)[1:])
    if 1 not in message:
        return None
    params = _submessage(message, 1)
    clean_type = _submessage(params, 1).get(1, [0])[-1]

    if clean_type == CLEAN_TYPE_VACUUM:
        return "vacuum"
    if clean_type != CLEAN_TYPE_VACUUM_AND_MOP:
        return None
    if dps10 in MOP_LEVELS:
        return f"mop_{dps10}"
    return f"mop_{MOP_LEVELS[_submessage(params, 4).get(1, [0])[-1]]}"


# S1 Pro Suction Power definitions
# DPS 9: Internal suction level (gentle, normal, strong, max)
# DPS 158: Display suction level (Quiet, Standard, Turbo, Max)
SUCTION_POWER_LEVELS = {
    "quiet": {
        "name": "Quiet",
        "dps9": "gentle",
        "dps158": "Quiet",
        "icon": "mdi:fan-speed-1"
    },
    "standard": {
        "name": "Standard",
        "dps9": "normal",
        "dps158": "Standard",
        "icon": "mdi:fan-speed-2"
    },
    "turbo": {
        "name": "Turbo",
        "dps9": "strong",
        "dps158": "Turbo",
        "icon": "mdi:fan-speed-3"
    },
    "max": {
        "name": "Max",
        "dps9": "max",
        "dps158": "Max",
        "icon": "mdi:fan"
    }
}

# Map DPS 9 values to suction power keys
DPS9_TO_SUCTION_MAP = {
    "gentle": "quiet",
    "normal": "standard",
    "strong": "turbo",
    "max": "max",
    # Fallback mappings
    "middle": "standard",
    "low": "quiet",
    "high": "turbo",
}

# Map DPS 158 values to suction power keys
DPS158_TO_SUCTION_MAP = {
    "Quiet": "quiet",
    "Standard": "standard",
    "Turbo": "turbo",
    "Max": "max",
}

# Water level definitions
WATER_LEVELS = {
    "low": {"name": "Low", "dps10": "low", "icon": "mdi:water-outline"},
    "middle": {"name": "Medium", "dps10": "middle", "icon": "mdi:water"},
    "high": {"name": "High", "dps10": "high", "icon": "mdi:water-plus"},
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the select platform."""
    discovered_devices = hass.data[DOMAIN][config_entry.entry_id][CONF_DISCOVERED_DEVICES]

    logger.debug("Setting up select entities for discovered devices: %s", discovered_devices)

    entities = []
    for device_id, props in discovered_devices.items():
        coordinator = props[CONF_COORDINATOR]
        
        # Add Cleaning Mode Select
        entities.append(CleaningModeSelect(coordinator=coordinator))
        
        # Add Suction Power Select
        entities.append(SuctionPowerSelect(coordinator=coordinator))
        
        # Add Water Level Select
        entities.append(WaterLevelSelect(coordinator=coordinator))
    
    async_add_entities(entities)


class CleaningModeSelect(CoordinatorEntity, SelectEntity):
    """Select entity for cleaning mode."""

    _attr_name = "Cleaning Mode"
    _attr_icon = "mdi:broom"
    _attr_entity_category = EntityCategory.CONFIG
    
    # Grace period for availability
    AVAILABILITY_GRACE_PERIOD = 90

    def __init__(self, coordinator):
        """Initialize the select entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.tuya_client.device_id}_cleaning_mode"
        self._last_valid_time = time.time()
        self._last_option = None
        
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
        
        # Use grace period
        time_since_valid = time.time() - self._last_valid_time
        return time_since_valid < self.AVAILABILITY_GRACE_PERIOD

    @property
    def options(self) -> list[str]:
        """Return available options."""
        return [CLEANING_MODES[mode]["name"] for mode in CLEANING_MODES.keys()]

    @property
    def current_option(self) -> str | None:
        """Return the currently selected option."""
        if not self.coordinator.data:
            return self._last_option
        
        dps154 = self.coordinator.data.get("154", "")
        dps10 = self.coordinator.data.get("10", None)
        
        if dps154:
            try:
                mode = decode_cleaning_mode(dps154, dps10)
            except Exception as e:
                logger.debug("Error parsing DPS 154 %s: %s", dps154, e)
            else:
                self._last_option = CLEANING_MODES[mode]["name"] if mode else None

        return self._last_option

    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        # Find the mode by name
        selected_mode = None
        for mode_key, mode_config in CLEANING_MODES.items():
            if mode_config["name"] == option:
                selected_mode = mode_key
                break
        
        if not selected_mode:
            logger.error(f"Invalid cleaning mode selected: {option}")
            return
        
        mode_config = CLEANING_MODES[selected_mode]
        logger.info(f"Setting cleaning mode to: {mode_config['name']}")
        
        try:
            # Set DPS 154
            await self.coordinator.tuya_client.async_set({"154": mode_config["dps154"]})
            await asyncio.sleep(0.5)
            
            # Set DPS 10 if needed (for mopping modes)
            if mode_config["dps10"]:
                await self.coordinator.tuya_client.async_set({"10": mode_config["dps10"]})
            await asyncio.sleep(0.5)
            
            # Refresh state
            await self.coordinator.async_request_refresh()
            
            logger.info(f"Cleaning mode set to: {mode_config['name']}")
        except Exception as e:
            logger.error(f"Failed to set cleaning mode: {e}")


class SuctionPowerSelect(CoordinatorEntity, SelectEntity):
    """Select entity for suction power control.
    
    This entity allows users to change the vacuum's suction power level,
    similar to the Eufy Clean app. The S1 Pro supports 4 levels:
    - Quiet: Low power for quiet operation
    - Standard: Normal cleaning power
    - Turbo: High power for deep cleaning
    - Max: Maximum suction for tough dirt
    """

    _attr_name = "Suction Power"
    _attr_entity_category = EntityCategory.CONFIG
    
    # Grace period for availability
    AVAILABILITY_GRACE_PERIOD = 90

    def __init__(self, coordinator):
        """Initialize the select entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.tuya_client.device_id}_suction_power"
        self._last_valid_time = time.time()
        self._last_suction_key = "standard"  # Default
        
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
        # Check if DPS 9 or DPS 158 is present
        if self.coordinator.data is not None:
            if "9" in self.coordinator.data or "158" in self.coordinator.data:
                self._last_valid_time = time.time()
                return True
        
        # Use grace period
        time_since_valid = time.time() - self._last_valid_time
        return time_since_valid < self.AVAILABILITY_GRACE_PERIOD

    @property
    def icon(self) -> str:
        """Return icon based on current suction level."""
        suction_key = self._get_current_suction_key()
        if suction_key and suction_key in SUCTION_POWER_LEVELS:
            return SUCTION_POWER_LEVELS[suction_key]["icon"]
        return "mdi:fan"

    @property
    def options(self) -> list[str]:
        """Return available suction power options."""
        return [SUCTION_POWER_LEVELS[level]["name"] for level in SUCTION_POWER_LEVELS.keys()]

    def _get_current_suction_key(self) -> str | None:
        """Get the current suction power key from DPS values."""
        if not self.coordinator.data:
            return self._last_suction_key
        
        # Check DPS 9 first (internal suction level)
        dps9 = self.coordinator.data.get("9", "")
        if dps9 and dps9 in DPS9_TO_SUCTION_MAP:
            suction_key = DPS9_TO_SUCTION_MAP[dps9]
            self._last_suction_key = suction_key
            return suction_key
        
        # Check DPS 158 as fallback (display suction level)
        dps158 = self.coordinator.data.get("158", "")
        if dps158 and dps158 in DPS158_TO_SUCTION_MAP:
            suction_key = DPS158_TO_SUCTION_MAP[dps158]
            self._last_suction_key = suction_key
            return suction_key
        
        return self._last_suction_key

    @property
    def current_option(self) -> str | None:
        """Return the currently selected suction power level."""
        suction_key = self._get_current_suction_key()
        if suction_key and suction_key in SUCTION_POWER_LEVELS:
            return SUCTION_POWER_LEVELS[suction_key]["name"]
        return None

    async def async_select_option(self, option: str) -> None:
        """Change the suction power level."""
        # Find the suction level by name
        selected_level = None
        for level_key, level_config in SUCTION_POWER_LEVELS.items():
            if level_config["name"] == option:
                selected_level = level_key
                break
        
        if not selected_level:
            logger.error(f"Invalid suction power level selected: {option}")
            return
        
        level_config = SUCTION_POWER_LEVELS[selected_level]
        logger.info(f"Setting suction power to: {level_config['name']}")
        
        try:
            # Set both DPS 9 and DPS 158 for S1 Pro
            # Some firmware versions use DPS 9, others use DPS 158
            await self.coordinator.tuya_client.async_set({
                "9": level_config["dps9"],
                "158": level_config["dps158"]
            })
            
            await asyncio.sleep(0.5)
            
            # Refresh state
            await self.coordinator.async_request_refresh()
            
            logger.info(f"Suction power set to: {level_config['name']}")
        except Exception as e:
            logger.error(f"Failed to set suction power: {e}")


class WaterLevelSelect(CoordinatorEntity, SelectEntity):
    """Select entity for water level control (mopping mode).
    
    This entity allows users to change the water output level during mopping.
    Only applicable when in Vacuum and Mop mode.
    """

    _attr_name = "Water Level"
    _attr_entity_category = EntityCategory.CONFIG
    
    # Grace period for availability
    AVAILABILITY_GRACE_PERIOD = 90

    def __init__(self, coordinator):
        """Initialize the select entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.tuya_client.device_id}_water_level"
        self._last_valid_time = time.time()
        self._last_level = "middle"
        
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
        if self.coordinator.data is not None and "10" in self.coordinator.data:
            self._last_valid_time = time.time()
            return True
        
        # Use grace period
        time_since_valid = time.time() - self._last_valid_time
        return time_since_valid < self.AVAILABILITY_GRACE_PERIOD

    @property
    def icon(self) -> str:
        """Return icon based on current water level."""
        if not self.coordinator.data:
            return "mdi:water"
        
        dps10 = self.coordinator.data.get("10", "")
        if dps10 in WATER_LEVELS:
            return WATER_LEVELS[dps10]["icon"]
        return "mdi:water"

    @property
    def options(self) -> list[str]:
        """Return available water level options."""
        return [WATER_LEVELS[level]["name"] for level in WATER_LEVELS.keys()]

    @property
    def current_option(self) -> str | None:
        """Return the currently selected water level."""
        if not self.coordinator.data:
            if self._last_level in WATER_LEVELS:
                return WATER_LEVELS[self._last_level]["name"]
            return None
        
        dps10 = self.coordinator.data.get("10", "")
        
        if dps10 in WATER_LEVELS:
            self._last_level = dps10
            return WATER_LEVELS[dps10]["name"]
        
        # Return last known level
        if self._last_level in WATER_LEVELS:
            return WATER_LEVELS[self._last_level]["name"]
        
        return None

    async def async_select_option(self, option: str) -> None:
        """Change the water level."""
        # Find the level by name
        selected_level = None
        for level_key, level_config in WATER_LEVELS.items():
            if level_config["name"] == option:
                selected_level = level_key
                break
        
        if not selected_level:
            logger.error(f"Invalid water level selected: {option}")
            return
        
        level_config = WATER_LEVELS[selected_level]
        logger.info(f"Setting water level to: {level_config['name']}")
        
        try:
            await self.coordinator.tuya_client.async_set({"10": level_config["dps10"]})
            await asyncio.sleep(0.5)
            await self.coordinator.async_request_refresh()
            
            logger.info(f"Water level set to: {level_config['name']}")
        except Exception as e:
            logger.error(f"Failed to set water level: {e}")
