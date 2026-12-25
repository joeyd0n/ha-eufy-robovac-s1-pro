"""Start and end of Do Not Disturb."""
from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_DISCOVERED_DEVICES, CONF_SETTINGS, DOMAIN
from .eufy_clean.proto.cloud.undisturbed_pb2 import Undisturbed
from .robot_settings import DO_NOT_DISTURB, RobotSettingEntity, RobotSettings, as_time


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    discovered_devices = hass.data[DOMAIN][config_entry.entry_id][CONF_DISCOVERED_DEVICES]
    for props in discovered_devices.values():
        settings = props[CONF_SETTINGS]
        async_add_entities(
            [
                DoNotDisturbTime(settings, "begin", "Do Not Disturb Start", "mdi:bell-sleep"),
                DoNotDisturbTime(settings, "end", "Do Not Disturb End", "mdi:bell-ring"),
            ]
        )


class DoNotDisturbTime(RobotSettingEntity, TimeEntity):
    """One end of the Do Not Disturb period. point is its field in the message."""

    def __init__(self, settings: RobotSettings, point: str, name: str, icon: str) -> None:
        super().__init__(settings, DO_NOT_DISTURB, f"do_not_disturb_{point}", name, icon)
        self._point = point

    @property
    def native_value(self) -> time | None:
        current = self.settings.get(DO_NOT_DISTURB)
        if current is None or not current.HasField(self._point):
            return None
        return as_time(getattr(current, self._point))

    async def async_set_value(self, value: time) -> None:
        def change(settings: Undisturbed) -> None:
            point = getattr(settings, self._point)
            point.hour = value.hour
            point.minute = value.minute

        await self.settings.async_change_do_not_disturb(change)
