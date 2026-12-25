from homeassistant.components.number import NumberEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_COORDINATOR, CONF_DISCOVERED_DEVICES, DOMAIN, VOLUME_DPS
from .mixins import GROUP_SETTINGS, GroupedNameMixin, CoordinatorTuyaDeviceUniqueIDMixin


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_devices: AddEntitiesCallback,
) -> None:
    discovered_devices = hass.data[DOMAIN][config_entry.entry_id][CONF_DISCOVERED_DEVICES]

    for props in discovered_devices.values():
        _add_when_reported(config_entry, props[CONF_COORDINATOR], async_add_devices)


def _add_when_reported(config_entry: ConfigEntry, coordinator, async_add_devices: AddEntitiesCallback) -> None:
    """Add the volume once the vacuum reports it, which can be after startup."""
    added = False

    @callback
    def check() -> None:
        nonlocal added
        if not added and VOLUME_DPS in (coordinator.data or {}):
            added = True
            async_add_devices([VolumeNumberInput(coordinator=coordinator)])

    config_entry.async_on_unload(coordinator.async_add_listener(check))
    check()


class VolumeNumberInput(GroupedNameMixin, CoordinatorTuyaDeviceUniqueIDMixin, CoordinatorEntity, NumberEntity):
    _attr_name = GROUP_SETTINGS + "Volume"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = "slider"
    _attr_native_step = 5
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_unit_of_measurement = PERCENTAGE

    @property
    def icon(self) -> str | None:
        value = self.native_value
        if value is not None:
            if value == 0:
                return "mdi:volume-off"
            elif value < 40:
                return "mdi:volume-low"
            elif value < 70:
                return "mdi:volume-medium"
            else:
                return "mdi:volume-high"
        return "mdi:volume-medium"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data:
            value = self.coordinator.data.get(VOLUME_DPS)
            if value is not None:
                try:
                    return float(value)
                except (ValueError, TypeError):
                    return None
        return None

    async def async_set_native_value(self, value: float) -> None:
        value = round(value)
        await self.coordinator.async_set_dps({VOLUME_DPS: value})
