"""Live floor map shown as a camera."""
from homeassistant.components.camera import Camera
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_DISCOVERED_DEVICES, CONF_MAP, DOMAIN
from .robot_map import RobotMap


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    discovered_devices = hass.data[DOMAIN][config_entry.entry_id][CONF_DISCOVERED_DEVICES]
    async_add_entities(MapCamera(props[CONF_MAP]) for props in discovered_devices.values())


class MapCamera(Camera):
    """The vacuum's floor map, redrawn as it moves."""

    _attr_name = "Map"
    _attr_icon = "mdi:floor-plan"
    _attr_should_poll = False

    def __init__(self, robot_map: RobotMap) -> None:
        super().__init__()
        self.content_type = "image/png"
        self._map = robot_map
        device_id = robot_map.coordinator.tuya_client.device_id
        self._attr_unique_id = f"{device_id}_map"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, device_id)}, manufacturer="Eufy")

    @property
    def available(self) -> bool:
        return self._map.image is not None

    @property
    def is_streaming(self) -> bool:
        """Home Assistant shows "streaming" when true, otherwise "idle"."""
        return self._map.is_live

    @property
    def extra_state_attributes(self) -> dict:
        return {"rooms": {str(room_id): name for room_id, name in self._map.rooms.items()}}

    async def async_camera_image(self, width: int | None = None, height: int | None = None) -> bytes | None:
        return self._map.image

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._map.async_add_listener(self.async_write_ha_state))
        # The map reports no change when its connection drops, so check on every poll too
        self.async_on_remove(self._map.coordinator.async_add_listener(self.async_write_ha_state))
