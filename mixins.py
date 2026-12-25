from homeassistant.helpers.entity import DeviceInfo

from .const import DOMAIN

MAIN_DEVICE = {"manufacturer": "Eufy", "name": "Eufy RoboVac S1 Pro", "model": "RoboVac S1 Pro (T2080)"}

# Home Assistant can't show custom sections on a device page, but it sorts each
# section by name. Starting the names with their group keeps a group together.
GROUP_ROOM = "Room: "
GROUP_STATION = "Base: "
GROUP_SETTINGS = "Robot: "


def device_info(device_id: str) -> DeviceInfo:
    return DeviceInfo(identifiers={(DOMAIN, device_id)}, manufacturer="Eufy")


def name_without_group(name: str) -> str:
    for group in (GROUP_ROOM, GROUP_STATION, GROUP_SETTINGS):
        name = name.removeprefix(group)
    return name


class GroupedNameMixin:
    """For entities with a group in their name. Put it before Home Assistant's classes."""

    @property
    def suggested_object_id(self) -> str:
        """Leave the group out of new entity ids, so they match the example dashboard card."""
        return name_without_group(self.name)


class CoordinatorTuyaDeviceUniqueIDMixin:
    @property
    def device_info(self) -> DeviceInfo:
        return device_info(self.coordinator.tuya_client.device_id)

    @property
    def unique_id(self) -> str:
        slug = name_without_group(self.name).lower().replace(" ", "_")

        return self.coordinator.tuya_client.device_id + "-" + slug
