import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DO_NOT_DISTURB_DPS, DOMAIN, SETTINGS_DPS, STATION_DPS
from .tuya import Message, TuyaDevice, TuyaException
from .vacuum import RobovacState, decode_dps153_to_state

logger = logging.getLogger(__name__)

# The S1 Pro leaves these out of its reply to a local poll and only pushes them
# when they change: 153 = running status, 154 = cleaning mode, 167 = statistics.
# Without a starting value their entities stay unknown until the next push.
# Command echoes (5, 152) are left out on purpose: a stale "pause" would make
# Start resume instead of starting a new clean.
PUSH_ONLY_DPS = ("153", "154", "167")
# Settings are looked up in the cloud but not saved: some are sent back as a whole
# when one changes, so an outdated copy could undo a change made in the app.
CLOUD_DPS = (*PUSH_ONLY_DPS, STATION_DPS, DO_NOT_DISTURB_DPS, SETTINGS_DPS)
STORAGE_VERSION = 1
SAVE_DELAY = 10  # seconds
CLOUD_REFRESH_INTERVAL = 60  # seconds between cloud lookups when the connection keeps dropping


def _push_only(dps: dict | None, keys: tuple[str, ...] = PUSH_ONLY_DPS) -> dict:
    """Return the non-empty push-only values in dps."""
    return {key: dps[key] for key in keys if dps and dps.get(key)}


class EufyTuyaDataUpdateCoordinator(DataUpdateCoordinator):
    """Coordinator for Eufy Tuya devices with improved resilience.
    
    FIXED: Added state preservation during temporary disconnections
    and improved availability tracking.
    """
    
    def __init__(
        self,
        *args,
        host: str,
        device_id: str,
        local_key: str,
        fetch_cloud_dps: Callable[[], Awaitable[dict | None]],
        **kwargs,
    ):
        super().__init__(*args, **kwargs)

        self.tuya_client = TuyaDevice(device_id=device_id, local_key=local_key, host=host)
        
        self.tuya_client.on_reconnect = self._on_reconnect
        self._fetch_cloud_dps = fetch_cloud_dps
        self._cloud_task: asyncio.Task | None = None
        self._last_cloud_refresh = 0.0
        self._pushed_since_reconnect: set[str] = set()

        self._cached_data = {}  # Preserve data during brief disconnections

        self._store = Store(self.hass, STORAGE_VERSION, f"{DOMAIN}.{device_id}")

        extra_handler_list = [self.handle_tuya_message]

        for message_type in [Message.GET_COMMAND, Message.GRATUITOUS_UPDATE]:
            if message_type not in self.tuya_client._handlers:
                self.tuya_client._handlers[message_type] = extra_handler_list
            else:
                self.tuya_client._handlers[message_type] += extra_handler_list

    async def async_seed_dps(self, cloud_dps: dict | None) -> None:
        """Give push-only DPS a starting value. Call before the first refresh.

        Uses the snapshot in the Tuya cloud device list, then the values saved
        from the last run. Anything the device sends locally replaces both.
        """
        stored = _push_only(await self._store.async_load())
        # Activity saved mid-clean is probably over by now; only trust "docked".
        if "153" in stored and decode_dps153_to_state(stored["153"])[0] != RobovacState.DOCKED:
            del stored["153"]

        cloud = _push_only(cloud_dps, CLOUD_DPS)
        self._cached_data = {**stored, **cloud, **self._cached_data}
        logger.debug(
            "Starting values for push-only DPS: from cloud %s, from storage %s, missing %s",
            sorted(cloud),
            sorted(set(stored) - set(cloud)),
            [key for key in CLOUD_DPS if key not in self._cached_data],
        )

    async def async_set_dps(self, dps: dict) -> None:
        """Send values to the vacuum; raises an error Home Assistant can show."""
        try:
            await self.tuya_client.async_set(dps)
        except TuyaException as e:
            raise HomeAssistantError(f"Could not reach the vacuum: {e}") from e

    @callback
    def _on_reconnect(self) -> None:
        """Look up push-only values, which may have changed during the gap."""
        self._pushed_since_reconnect.clear()
        if self._cloud_task is None or self._cloud_task.done():
            self._cloud_task = self.hass.async_create_background_task(
                self._async_refresh_push_only(), f"{DOMAIN} cloud status"
            )

    async def _async_refresh_push_only(self) -> None:
        wait = self._last_cloud_refresh + CLOUD_REFRESH_INTERVAL - time.monotonic()
        if self._last_cloud_refresh and wait > 0:
            await asyncio.sleep(wait)
        self._last_cloud_refresh = time.monotonic()
        try:
            cloud = _push_only(await self._fetch_cloud_dps(), CLOUD_DPS)
        except Exception as e:
            logger.debug("Could not look up the status in the cloud: %s", type(e).__name__)
            return
        # What the vacuum sent itself is newer
        new = {key: value for key, value in cloud.items() if key not in self._pushed_since_reconnect}
        logger.debug("Values refreshed from the cloud after a connection gap: %s", sorted(new))
        self.handle_new_dps(new, async_set_updated_data_upon_change=True)

    def handle_new_dps(self, new_dps: dict, async_set_updated_data_upon_change: bool = False):
        """Process new DPS data from the device.
        
        FIXED: Improved data merging to preserve state during updates.
        """
        # FIXED: Start with cached data to preserve values during partial updates
        existing_dps = (self._cached_data or {}).copy()
        
        # Update with current coordinator data
        if self.data:
            existing_dps.update(self.data)

        # FIXED: Compare the MERGED result against the existing state.
        # The previous `new_dps != existing_dps` compared a (often partial)
        # push payload against the full dict, so every push - even one
        # repeating the current value - counted as a change, and a full poll
        # identical to state was still handled correctly only by accident.
        merged_dps = existing_dps.copy()
        if new_dps:
            merged_dps.update(new_dps)
        changed = merged_dps != existing_dps

        if changed:
            if _push_only(merged_dps) != _push_only(existing_dps):
                self._store.async_delay_save(lambda: _push_only(self._cached_data), SAVE_DELAY)

            existing_dps = merged_dps
            
            # Update cache
            self._cached_data = existing_dps.copy()
            
            # FIXED: DPS dump moved to DEBUG - it was logging the full table
            # at INFO on every update
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug("=== Eufy Robovac DPS Debug ===")
                logger.debug("Device ID: %s", self.tuya_client.device_id)
                for dps_id, value in sorted(existing_dps.items(), key=lambda x: int(x[0]) if x[0].isdigit() else 999):
                    logger.debug("  DPS %s: %s (type: %s)", dps_id, value, type(value).__name__)
                logger.debug("=== End DPS Debug ===")

            if async_set_updated_data_upon_change:
                # only do this if there were changes as to not spam the state machine
                self.async_set_updated_data(existing_dps)

        return existing_dps

    async def handle_tuya_message(self, message, _):
        """Handle incoming Tuya messages.
        
        FIXED: Added error handling for message processing.
        """
        try:
            if message.payload and "dps" in message.payload:
                self._pushed_since_reconnect.update(message.payload["dps"])
                self.handle_new_dps(dict(message.payload["dps"]), async_set_updated_data_upon_change=True)
        except Exception as e:
            logger.warning(f"Error handling Tuya message: {e}")

    async def _async_update_data(self):
        """Ask the vacuum for its state and wait for the reply.

        The reply itself arrives through handle_tuya_message.
        """
        try:
            await self.tuya_client.async_poll()
        except (TuyaException, asyncio.TimeoutError) as e:
            # Keep the last values during brief network issues
            if self.data is not None and self.tuya_client.is_available:
                logger.debug("Poll failed, keeping the last values: %r", e)
                return self.data
            raise UpdateFailed(f"No reply from the vacuum: {e!r}") from e

        return self.handle_new_dps({})

    async def async_shutdown(self):
        """Stop polling and close the connection."""
        await super().async_shutdown()
        if self._cloud_task:
            self._cloud_task.cancel()
        await self.tuya_client.async_shutdown()
