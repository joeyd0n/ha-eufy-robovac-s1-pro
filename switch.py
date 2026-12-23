from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_COORDINATOR, CONF_DISCOVERED_DEVICES, DOMAIN, RobovacDPs
from .mixins import CoordinatorTuyaDeviceUniqueIDMixin


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_devices: AddEntitiesCallback,
) -> None:
    discovered_devices = hass.data[DOMAIN][config_entry.entry_id][CONF_DISCOVERED_DEVICES]

    for props in discovered_devices.values():
        _add_when_reported(config_entry, props[CONF_COORDINATOR], async_add_devices)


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


class AutoReturnCleaningSwitch(CoordinatorTuyaDeviceUniqueIDMixin, CoordinatorEntity, SwitchEntity):

    _attr_name = "Auto-return cleaning"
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
