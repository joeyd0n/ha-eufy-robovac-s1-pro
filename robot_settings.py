"""Robot settings that only arrive in pushes: Do Not Disturb, visual anti-drop and height detection."""
import logging
from base64 import b64decode, b64encode
from collections.abc import Callable
from datetime import time
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DO_NOT_DISTURB_DPS, SETTINGS_DPS
from .coordinators import EufyTuyaDataUpdateCoordinator
from .eufy_clean.proto.cloud.undisturbed_pb2 import Undisturbed, UndisturbedRequest, UndisturbedResponse
from .eufy_clean.utils import decode, encode_message, encode_varint
from .mixins import GROUP_SETTINGS, GroupedNameMixin, device_info
from .vacuum import parse_protobuf_fields

_LOGGER = logging.getLogger(__name__)

CONFIRM_TIMEOUT = 30  # seconds the vacuum gets to report a changed setting back
# Fields of DPS 176 on the S1 Pro. They are not in eufy-clean's message definition.
FIELD_ANTI_DROP = 105
FIELD_HEIGHT_DETECTION = 107
HEIGHT_DETECTION = {"Safe": 1, "Medium": 2, "Free": 3}

DO_NOT_DISTURB = "do_not_disturb"
ANTI_DROP = "anti_drop"
HEIGHT = "height_detection"


class RobotSettings:
    """Remembers the last reported value of each setting and sends changes."""

    def __init__(self, hass: HomeAssistant, coordinator: EufyTuyaDataUpdateCoordinator) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self._reported: dict[str, Any] = {}
        self._pending: dict[str, tuple[Any, Callable[[], None]]] = {}  # sent, not yet reported back
        self._last_raw: dict[str, str] = {}
        self._on_update()

    @callback
    def async_start(self) -> Callable[[], None]:
        """Follow the vacuum's updates. Returns a function that stops it."""
        unsubscribe = self.coordinator.async_add_listener(self._on_update)

        @callback
        def stop() -> None:
            unsubscribe()
            for key in list(self._pending):
                self._clear_pending(key)

        return stop

    def get(self, key: str) -> Any:
        """The current value of a setting, or None until the vacuum has reported it."""
        return self._pending[key][0] if key in self._pending else self._reported.get(key)

    @callback
    def _on_update(self) -> None:
        for dps, read in ((DO_NOT_DISTURB_DPS, self._read_do_not_disturb), (SETTINGS_DPS, self._read_settings)):
            raw = (self.coordinator.data or {}).get(dps)
            if not raw or raw == self._last_raw.get(dps):
                continue
            self._last_raw[dps] = raw
            try:
                values = read(raw)
            except Exception as e:
                _LOGGER.debug("Could not read DPS %s: %s", dps, type(e).__name__)
                continue
            for key, value in values.items():
                self._reported[key] = value
                self._clear_pending(key)

    @staticmethod
    def _read_do_not_disturb(raw: str) -> dict[str, Any]:
        report = decode(UndisturbedResponse, raw)
        return {DO_NOT_DISTURB: report.undisturbed} if report.HasField("undisturbed") else {}

    @staticmethod
    def _read_settings(raw: str) -> dict[str, Any]:
        values = {}
        data = b64decode(raw)
        start = next(i for i, byte in enumerate(data) if byte < 0x80) + 1  # after the length
        fields = parse_protobuf_fields(data[start:])
        if FIELD_ANTI_DROP in fields:
            # An on/off setting is a message of its own, and empty when off
            values[ANTI_DROP] = bool(parse_protobuf_fields(fields[FIELD_ANTI_DROP][-1]).get(1, [0])[-1])
        height = fields.get(FIELD_HEIGHT_DETECTION, [None])[-1]
        if height in HEIGHT_DETECTION.values():
            values[HEIGHT] = height
        return values

    async def async_change_do_not_disturb(self, change: Callable[[Undisturbed], None]) -> None:
        """Change the switch or the times. They are sent together, so the rest must be known."""
        current = self.get(DO_NOT_DISTURB)
        if current is None:
            raise HomeAssistantError(
                "The vacuum has not sent its Do Not Disturb settings yet. Change them in the Eufy app first."
            )
        new = Undisturbed()
        new.CopyFrom(current)
        change(new)
        await self._async_send(
            DO_NOT_DISTURB, new, {DO_NOT_DISTURB_DPS: encode_message(UndisturbedRequest(undisturbed=new))}
        )

    # The next two send only their own setting, as eufy-clean does for height detection

    async def async_set_anti_drop(self, on: bool) -> None:
        value = b"\x08\x01" if on else b"\x08\x00"
        body = encode_varint(FIELD_ANTI_DROP << 3 | 2) + encode_varint(len(value)) + value
        await self._async_send(ANTI_DROP, on, {SETTINGS_DPS: _with_length(body)})

    async def async_set_height_detection(self, value: int) -> None:
        body = encode_varint(FIELD_HEIGHT_DETECTION << 3) + encode_varint(value)
        await self._async_send(HEIGHT, value, {SETTINGS_DPS: _with_length(body)})

    async def _async_send(self, key: str, value: Any, dps: dict[str, str]) -> None:
        await self.coordinator.async_set_dps(dps)
        self._clear_pending(key)
        if self._reported.get(key) != value:

            @callback
            def on_timeout(_now) -> None:
                self._pending.pop(key, None)
                _LOGGER.warning("The vacuum did not confirm the new %s setting; showing its last reported value", key)
                self.coordinator.async_update_listeners()

            self._pending[key] = (value, async_call_later(self.hass, CONFIRM_TIMEOUT, on_timeout))
        self.coordinator.async_update_listeners()

    def _clear_pending(self, key: str) -> None:
        if key in self._pending:
            self._pending.pop(key)[1]()


class RobotSettingEntity(GroupedNameMixin, CoordinatorEntity):
    """Base class for entities that show one of these settings."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, settings: RobotSettings, setting: str, key: str, name: str, icon: str) -> None:
        super().__init__(coordinator=settings.coordinator)
        self.settings = settings
        self._setting = setting
        device_id = settings.coordinator.tuya_client.device_id
        self._attr_name = GROUP_SETTINGS + name
        self._attr_icon = icon
        self._attr_unique_id = f"{device_id}_setting_{key}"
        self._attr_device_info = device_info(device_id)

    @property
    def available(self) -> bool:
        """Only once the vacuum has reported the setting."""
        return super().available and self.settings.get(self._setting) is not None


def _with_length(body: bytes) -> str:
    return b64encode(encode_varint(len(body)) + body).decode()


def as_time(point: Undisturbed.TimePoint) -> time:
    return time(point.hour % 24, point.minute % 60)
