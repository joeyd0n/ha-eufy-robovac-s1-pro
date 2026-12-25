"""Base station: settings, manual actions and water levels (DPS 173)."""
import asyncio
import logging
from collections.abc import Callable

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, STATION_DPS
from .coordinators import EufyTuyaDataUpdateCoordinator
from .eufy_clean.proto.cloud.station_pb2 import (
    AutoActionCfg,
    ManualActionCmd,
    StationRequest,
    StationResponse,
)
from .eufy_clean.utils import decode, encode_message

_LOGGER = logging.getLogger(__name__)

CONFIRM_TIMEOUT = 30  # seconds the station gets to report a changed setting back
WATER_LEVELS = ["Empty", "Very low", "Low", "Medium", "High"]  # by StationResponse.WaterLevel


class Station:
    """Follows what the station reports and sends it commands.

    All settings travel as one message, so a change is always made to a copy of
    the settings the station reported. Without those, changing one setting could
    reset the others, so it is refused.
    """

    def __init__(self, hass: HomeAssistant, coordinator: EufyTuyaDataUpdateCoordinator) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.clean_water: str | None = None
        self.clean_water_percent: int | None = None
        self.dirty_water: str | None = None
        self.water_activity: str | None = None  # a key of SUBSTATUS_DESCRIPTIONS
        self._reported: AutoActionCfg | None = None
        self._pending: AutoActionCfg | None = None  # sent, not yet reported back
        self._cancel_timeout: Callable[[], None] | None = None
        self._last_raw: str | None = None
        self._lock = asyncio.Lock()
        self._on_update()

    @callback
    def async_start(self) -> Callable[[], None]:
        """Follow the vacuum's updates. Returns a function that stops it."""
        unsubscribe = self.coordinator.async_add_listener(self._on_update)

        @callback
        def stop() -> None:
            unsubscribe()
            self._clear_pending()

        return stop

    @property
    def settings(self) -> AutoActionCfg | None:
        """The current settings, or None until the station has reported them."""
        return self._reported if self._pending is None else self._pending

    @callback
    def _on_update(self) -> None:
        raw = (self.coordinator.data or {}).get(STATION_DPS)
        if not raw or raw == self._last_raw:
            return
        self._last_raw = raw
        try:
            report = decode(StationResponse, raw)
        except Exception as e:
            _LOGGER.debug("Could not read station data %s: %s", raw, e)
            return

        # Not every report carries the settings
        if report.HasField("auto_cfg_status"):
            self._reported = report.auto_cfg_status
            self._clear_pending()
            # Without settings this could be one of our own commands sent back, whose
            # fields would be misread as activity
            if report.status.waste_water_recycling:
                self.water_activity = "dirty_water_removal"
            elif report.status.clear_water_adding:
                self.water_activity = "water_refilling"
            else:
                self.water_activity = None
        self._read_water(report)

    def _read_water(self, report: StationResponse) -> None:
        # "Empty" is never sent, it is simply missing. Take a missing level as empty
        # only if this report has other water data and the level was seen before.
        has_percent = report.HasField("clean_water")
        if not (has_percent or report.clean_level or report.dirty_level):
            return
        if has_percent:
            self.clean_water_percent = report.clean_water.value
        if report.clean_level or (self.clean_water and not has_percent):
            self.clean_water = _level_name(report.clean_level)
        elif has_percent:
            percent = report.clean_water.value
            self.clean_water = WATER_LEVELS[0 if percent == 0 else min(percent // 25, 3) + 1]
        if report.dirty_level or self.dirty_water:
            self.dirty_water = _level_name(report.dirty_level)

    async def async_change(self, change: Callable[[AutoActionCfg], None]) -> None:
        """Apply change to the settings and send them."""
        async with self._lock:
            if self.settings is None:
                raise HomeAssistantError(
                    "The base station has not sent its settings yet. "
                    "Change one of its settings in the Eufy app first."
                )
            new = AutoActionCfg()
            new.CopyFrom(self.settings)
            change(new)
            await self.coordinator.async_set_dps(
                {STATION_DPS: encode_message(StationRequest(auto_cfg=new))}
            )
            self._clear_pending()
            # The station may have confirmed it while the command was being sent
            if self._reported != new:
                self._pending = new
                self._cancel_timeout = async_call_later(self.hass, CONFIRM_TIMEOUT, self._on_timeout)
        self.coordinator.async_update_listeners()

    async def async_action(self, **action: bool) -> None:
        """Start or stop a manual action, such as go_dry=True."""
        await self.coordinator.async_set_dps(
            {STATION_DPS: encode_message(StationRequest(manual_cmd=ManualActionCmd(**action)))}
        )

    @callback
    def _on_timeout(self, _now) -> None:
        self._cancel_timeout = None
        if self._pending != self._reported:
            _LOGGER.warning("The base station did not confirm a changed setting; showing its last reported settings")
        self._pending = None
        self.coordinator.async_update_listeners()

    def _clear_pending(self) -> None:
        self._pending = None
        if self._cancel_timeout:
            self._cancel_timeout()
            self._cancel_timeout = None


def _level_name(level: int) -> str | None:
    return WATER_LEVELS[level] if level < len(WATER_LEVELS) else None


class StationEntity(CoordinatorEntity):
    """Base class for the station's entities."""

    def __init__(self, station: Station, key: str, name: str, icon: str) -> None:
        super().__init__(coordinator=station.coordinator)
        self.station = station
        device_id = station.coordinator.tuya_client.device_id
        self._attr_name = name
        self._attr_icon = icon
        self._attr_unique_id = f"{device_id}_station_{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, device_id)}, manufacturer="Eufy")


class StationSettingEntity(StationEntity):
    """A station setting. parts are the groups of settings it can be in."""

    def __init__(self, station: Station, key: str, name: str, icon: str, *parts: str) -> None:
        super().__init__(station, key, name, icon)
        self._parts = parts

    @property
    def available(self) -> bool:
        """Only once the station has reported this group of settings."""
        settings = self.station.settings
        return (
            super().available
            and settings is not None
            and (not self._parts or any(settings.HasField(part) for part in self._parts))
        )
