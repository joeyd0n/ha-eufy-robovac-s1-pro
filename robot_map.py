"""Live floor map and room cleaning for the S1 Pro.

The vacuum sends its map and room list only over an encrypted local channel. The
channel and the map decoding come from eufy-clean (see eufy_clean/README.md);
this module connects them to the integration.
"""
import asyncio
import logging
from collections.abc import Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .coordinators import EufyTuyaDataUpdateCoordinator
from .eufy_clean.api.map_render import render_map
from .eufy_clean.api.p2p.mapimage import build_map_data, build_overlay
from .eufy_clean.p2p_map import P2PMapFeed
from .eufy_clean.proto.cloud.control_pb2 import ModeCtrlRequest, SelectRoomsClean
from .eufy_clean.utils import deduplicate_names, encode_message
from .eufy_local_id_grabber.clients import TuyaAPISession
from .vacuum import RobovacState, decode_dps153_to_state

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
SAVE_DELAY = 60  # seconds
RENDER_INTERVAL = 1.5  # seconds between images while the vacuum moves

STATUS_BADGES = {
    "charging": "charging",
    "mop_washing": "washing",
    "mop_drying": "drying",
    "dust_collecting": "emptying",
    "station_activity": "station",
}


def build_room_clean_command(room_ids: list[int], map_id: int) -> str:
    """Return the DPS 152 value that cleans the rooms in the given order."""
    return encode_message(
        ModeCtrlRequest(
            method=ModeCtrlRequest.START_SELECT_ROOMS_CLEAN,
            select_rooms_clean=SelectRoomsClean(
                # The S1 Pro counts the order from 0
                rooms=[SelectRoomsClean.Room(id=room, order=i) for i, room in enumerate(room_ids)],
                clean_times=1,
                map_id=map_id,
            ),
        )
    )


class RobotMap:
    """Keeps the map up to date and sends room cleaning commands."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: EufyTuyaDataUpdateCoordinator,
        tuya_session: TuyaAPISession,
        host: str,
        local_key: str,
    ) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.image: bytes | None = None
        device_id = coordinator.tuya_client.device_id
        self._store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{device_id}.map")
        self._listeners: list[Callable[[], None]] = []
        self._render_task: asyncio.Task | None = None
        self._render_needed = False
        self._status = self._read_status()

        async def rtc_config() -> dict:
            return await hass.async_add_executor_job(tuya_session.get_rtc_config, device_id)

        self._feed = P2PMapFeed(
            hass,
            host=host,
            local_key=local_key,
            device_id=device_id,
            rtc_config=rtc_config,
            is_active=self._is_active,
            on_change=self._on_map_change,
            name=device_id,
        )

    async def async_start(self, entry: ConfigEntry) -> None:
        """Load the last map, then keep it updated until the entry unloads."""
        if stored := await self._store.async_load():
            self._feed.restore(stored)
            self._schedule_render()
        entry.async_on_unload(self.async_stop)
        entry.async_on_unload(self.coordinator.async_add_listener(self._on_status))
        self._feed.start()

    async def async_stop(self) -> None:
        await self._feed.stop()
        if self._render_task:
            self._render_task.cancel()

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call listener when the image or rooms change. Returns an unsubscribe function."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @property
    def is_live(self) -> bool:
        """True while the vacuum is on the move and sending map updates."""
        return self._feed.connected and self._is_active()

    @property
    def map_id(self) -> int:
        return self._feed.state.map_id

    @property
    def rooms(self) -> dict[int, str]:
        """Room names by room id, made unique."""
        rooms = self._feed.state.rooms
        names = deduplicate_names([room["name"] or f"Room {room['id'] + 1}" for room in rooms])
        return {room["id"]: name for room, name in zip(rooms, names)}

    async def async_clean_rooms(self, rooms: list[int | str]) -> None:
        """Clean the rooms in order. An int is a room id; text is a name, or else an id."""
        known = self.rooms
        if not known or not self.map_id:
            raise HomeAssistantError("The vacuum has not sent its room list yet")

        ids_by_name = {name.casefold(): room_id for room_id, name in known.items()}
        room_ids = []
        for room in rooms:
            text = str(room).strip()
            room_id = room if isinstance(room, int) and room in known else ids_by_name.get(text.casefold())
            if room_id is None and text.isdecimal() and int(text) in known:
                room_id = int(text)
            if room_id is None:
                raise HomeAssistantError(f"Unknown room '{room}'. Rooms: {', '.join(known.values())}")
            if room_id not in room_ids:
                room_ids.append(room_id)
        if not room_ids:
            raise HomeAssistantError("No rooms given")

        _LOGGER.debug("Cleaning rooms %s on map %s", room_ids, self.map_id)
        await self.coordinator.async_set_dps(
            {"152": build_room_clean_command(room_ids, self.map_id)}
        )

    def _read_status(self) -> tuple[RobovacState, str]:
        dps153 = (self.coordinator.data or {}).get("153")
        return decode_dps153_to_state(dps153) if dps153 else (RobovacState.UNKNOWN, "unknown")

    def _is_active(self) -> bool:
        return self._status[0] in (RobovacState.CLEANING, RobovacState.RETURNING)

    @callback
    def _on_status(self) -> None:
        status = self._read_status()
        if status == self._status:
            return
        moved_on = status[0] != self._status[0]
        self._status = status
        if moved_on:
            self._feed.poke()
        self._schedule_render()

    @callback
    def _on_map_change(self, changed: set[str]) -> None:
        self._store.async_delay_save(self._feed.dump, SAVE_DELAY)
        self._schedule_render()

    @callback
    def _schedule_render(self) -> None:
        self._render_needed = True
        if self._render_task is None or self._render_task.done():
            self._render_task = self.hass.async_create_background_task(
                self._async_render(), f"{DOMAIN} map image"
            )

    async def _async_render(self) -> None:
        while self._render_needed:
            self._render_needed = False
            state = self._feed.state
            if (map_data := build_map_data(state)) is not None:
                overlay = build_overlay(
                    map_data,
                    state,
                    robot_status=STATUS_BADGES.get(self._status[1]),
                    docked=self._status[0] == RobovacState.DOCKED,
                    cleaning=self._status[0] == RobovacState.CLEANING,
                )
                try:
                    self.image = await self.hass.async_add_executor_job(render_map, map_data, overlay)
                except Exception:
                    _LOGGER.exception("Could not draw the map")
            for listener in list(self._listeners):
                listener()
            await asyncio.sleep(RENDER_INTERVAL)
