"""Select platform for Eufy Robovac."""
import base64
import logging
from typing import Any
import asyncio

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_COORDINATOR, CONF_DISCOVERED_DEVICES, CONF_SETTINGS, CONF_STATION, DOMAIN
from .eufy_clean.proto.cloud.station_pb2 import AutoActionCfg, CollectDustCfg, CollectDustCfgV2, Duration, WashCfg
from .robot_settings import HEIGHT, HEIGHT_DETECTION, RobotSettingEntity, RobotSettings
from .station import Station, StationSettingEntity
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

        station = props[CONF_STATION]
        entities += [DryingTimeSelect(station), AutoEmptyFrequencySelect(station), MopWashFrequencySelect(station)]
        entities.append(HeightDetectionSelect(props[CONF_SETTINGS]))
    
    async_add_entities(entities)


class CleaningModeSelect(CoordinatorEntity, SelectEntity):
    """Select entity for cleaning mode."""

    _attr_name = "Cleaning Mode"
    _attr_icon = "mdi:broom"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator):
        """Initialize the select entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.tuya_client.device_id}_cleaning_mode"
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
        
        # Set DPS 154
        await self.coordinator.async_set_dps({"154": mode_config["dps154"]})
        await asyncio.sleep(0.5)
        
        # Set DPS 10 if needed (for mopping modes)
        if mode_config["dps10"]:
            await self.coordinator.async_set_dps({"10": mode_config["dps10"]})
        await asyncio.sleep(0.5)
        
        # Refresh state
        await self.coordinator.async_request_refresh()
        
        logger.info(f"Cleaning mode set to: {mode_config['name']}")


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

    def __init__(self, coordinator):
        """Initialize the select entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.tuya_client.device_id}_suction_power"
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
        return super().available and ("9" in self.coordinator.data or "158" in self.coordinator.data)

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
        
        # Set both DPS 9 and DPS 158 for S1 Pro
        # Some firmware versions use DPS 9, others use DPS 158
        await self.coordinator.async_set_dps({
            "9": level_config["dps9"],
            "158": level_config["dps158"]
        })
        
        await asyncio.sleep(0.5)
        
        # Refresh state
        await self.coordinator.async_request_refresh()
        
        logger.info(f"Suction power set to: {level_config['name']}")


class WaterLevelSelect(CoordinatorEntity, SelectEntity):
    """Select entity for water level control (mopping mode).
    
    This entity allows users to change the water output level during mopping.
    Only applicable when in Vacuum and Mop mode.
    """

    _attr_name = "Water Level"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator):
        """Initialize the select entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.tuya_client.device_id}_water_level"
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
        return super().available and "10" in self.coordinator.data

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
        
        await self.coordinator.async_set_dps({"10": level_config["dps10"]})
        await asyncio.sleep(0.5)
        await self.coordinator.async_request_refresh()
        
        logger.info(f"Water level set to: {level_config['name']}")


class StationSelect(StationSettingEntity, SelectEntity):
    """Base class for the base station's settings with several choices."""

    _attr_entity_category = EntityCategory.CONFIG

    def _get(self, settings: AutoActionCfg) -> str | None:
        raise NotImplementedError

    def _set(self, settings: AutoActionCfg, option: str) -> None:
        raise NotImplementedError

    @property
    def current_option(self) -> str | None:
        settings = self.station.settings
        return None if settings is None else self._get(settings)

    async def async_select_option(self, option: str) -> None:
        await self.station.async_change(lambda settings: self._set(settings, option))


class DryingTimeSelect(StationSelect):
    """How long the station dries the mop."""

    LEVELS = {"2 hours": Duration.SHORT, "3 hours": Duration.MEDIUM, "4 hours": Duration.LONG}
    _attr_options = list(LEVELS)

    def __init__(self, station: Station) -> None:
        super().__init__(station, "drying_time", "Drying Time", "mdi:timer-sand", "dry")

    def _get(self, settings: AutoActionCfg) -> str | None:
        return next((name for name, level in self.LEVELS.items() if level == settings.dry.duration.level), None)

    def _set(self, settings: AutoActionCfg, option: str) -> None:
        settings.dry.duration.level = self.LEVELS[option]


class AutoEmptyFrequencySelect(StationSelect):
    """How often the station empties the dust bin."""

    SMART = 2  # valid, but the compiled message has no name for it
    # The older of the two message formats can only count cleans
    CLEANS = {"Every clean": CollectDustCfg.ONCE, "Every 2 cleans": CollectDustCfg.TWICE}
    CHOICES = ["Smart", "15 min", "30 min", "45 min", "60 min"]

    def __init__(self, station: Station) -> None:
        super().__init__(station, "auto_empty_frequency", "Auto Empty Frequency", "mdi:delete-clock", "collectdust_v2", "collectdust")

    @property
    def options(self) -> list[str]:
        """The choices, plus the current setting if it is a different one."""
        settings = self.station.settings
        if settings is not None and not settings.HasField("collectdust_v2") and settings.HasField("collectdust"):
            return list(self.CLEANS)
        current = self.current_option
        return self.CHOICES if current is None or current in self.CHOICES else [*self.CHOICES, current]

    def _get(self, settings: AutoActionCfg) -> str | None:
        if not settings.HasField("collectdust_v2"):
            return next((name for name, cfg in self.CLEANS.items() if cfg == settings.collectdust.cfg), None)
        mode = settings.collectdust_v2.mode
        if mode.value == self.SMART:
            return "Smart"
        if mode.value == CollectDustCfgV2.Mode.BY_TIME:
            return f"{mode.time} min"
        if mode.value == CollectDustCfgV2.Mode.BY_TASK:
            return f"Every {mode.task} cleans" if mode.task > 1 else "Every clean"
        return None

    def _set(self, settings: AutoActionCfg, option: str) -> None:
        if option == self._get(settings):
            return
        if not settings.HasField("collectdust_v2"):
            settings.collectdust.cfg = self.CLEANS[option]
            return
        mode = settings.collectdust_v2.mode
        if option == "Smart":
            mode.value = self.SMART
        else:
            mode.value = CollectDustCfgV2.Mode.BY_TIME
            mode.time = int(option.split()[0])


class MopWashFrequencySelect(StationSelect):
    """What decides when the vacuum returns to wash its mop."""

    MODES = {
        "By room": WashCfg.BackwashFreq.ByPartition,
        "By time": WashCfg.BackwashFreq.ByTime,
        "By area": WashCfg.BackwashFreq.ByArea,
    }
    _attr_options = list(MODES)

    def __init__(self, station: Station) -> None:
        super().__init__(station, "wash_frequency", "Mop Wash Frequency", "mdi:calendar-sync", "wash")

    def _get(self, settings: AutoActionCfg) -> str | None:
        return next((name for name, mode in self.MODES.items() if mode == settings.wash.wash_freq.mode), None)

    def _set(self, settings: AutoActionCfg, option: str) -> None:
        settings.wash.wash_freq.mode = self.MODES[option]


class HeightDetectionSelect(RobotSettingEntity, SelectEntity):
    """How careful the vacuum is about low furniture."""

    _attr_options = list(HEIGHT_DETECTION)

    def __init__(self, settings: RobotSettings) -> None:
        super().__init__(settings, HEIGHT, "height_detection", "Height Detection", "mdi:arrow-expand-vertical")

    @property
    def current_option(self) -> str | None:
        value = self.settings.get(HEIGHT)
        return next((name for name, number in HEIGHT_DETECTION.items() if number == value), None)

    async def async_select_option(self, option: str) -> None:
        await self.settings.async_set_height_detection(HEIGHT_DETECTION[option])
