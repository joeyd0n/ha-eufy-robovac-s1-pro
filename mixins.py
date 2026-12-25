from homeassistant.helpers.entity import DeviceInfo

from .const import DOMAIN

MAIN_DEVICE = {"manufacturer": "Eufy", "name": "Eufy RoboVac S1 Pro", "model": "RoboVac S1 Pro (T2080)"}

# Home Assistant can't show custom sections on a device page, so each group of
# entities is a device of its own, linked to the vacuum.
GROUP_MAP = "map"
GROUP_ROOMS = "rooms"
GROUP_STATION = "station"
GROUP_SETTINGS = "settings"
GROUP_NAMES = {
    GROUP_MAP: "S1 Pro Map",
    GROUP_ROOMS: "S1 Pro Rooms",
    GROUP_STATION: "S1 Pro Base Station",
    GROUP_SETTINGS: "S1 Pro Robot Settings",
}


def group_device_info(device_id: str, group: str) -> DeviceInfo:
    """Device for one group of entities. The vacuum's own device must exist already."""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{device_id}_{group}")},
        manufacturer="Eufy",
        name=GROUP_NAMES[group],
        via_device=(DOMAIN, device_id),
    )


class CoordinatorTuyaDeviceUniqueIDMixin:
    _device_group: str | None = None  # one of GROUP_NAMES, or the vacuum itself

    @property
    def device_info(self) -> DeviceInfo:
        device_id = self.coordinator.tuya_client.device_id
        if self._device_group:
            return group_device_info(device_id, self._device_group)
        return DeviceInfo(identifiers={(DOMAIN, device_id)}, manufacturer="Eufy")

    @property
    def unique_id(self) -> str:
        slug = self.name.lower().replace(" ", "_")

        return self.coordinator.tuya_client.device_id + "-" + slug
