import logging
import time

from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN
from .tuya import Message, TuyaDevice
from .vacuum import RobovacState, decode_dps153_to_state

logger = logging.getLogger(__name__)

# The S1 Pro leaves these out of its reply to a local poll and only pushes them
# when they change: 153 = running status, 154 = cleaning mode, 167 = statistics.
# Without a starting value their entities stay unknown until the next push.
# Command echoes (5, 152) are left out on purpose: a stale "pause" would make
# Start resume instead of starting a new clean.
PUSH_ONLY_DPS = ("153", "154", "167")
STORAGE_VERSION = 1
SAVE_DELAY = 10  # seconds


def _push_only(dps: dict | None) -> dict:
    """Return the non-empty push-only values in dps."""
    return {key: dps[key] for key in PUSH_ONLY_DPS if dps and dps.get(key)}


class EufyTuyaDataUpdateCoordinator(DataUpdateCoordinator):
    """Coordinator for Eufy Tuya devices with improved resilience.
    
    FIXED: Added state preservation during temporary disconnections
    and improved availability tracking.
    """
    
    # FIXED: Grace period before considering data stale (in seconds)
    DATA_STALENESS_THRESHOLD = 120  # 2 minutes
    
    def __init__(self, *args, host: str, device_id: str, local_key: str, **kwargs):
        super().__init__(*args, **kwargs)

        self.tuya_client = TuyaDevice(device_id=device_id, local_key=local_key, host=host)
        
        # FIXED: Track last successful update time
        self._last_successful_update = time.time()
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

        cloud = _push_only(cloud_dps)
        self._cached_data = {**stored, **cloud, **self._cached_data}
        logger.debug(
            "Starting values for push-only DPS: from cloud %s, from storage %s, missing %s",
            sorted(cloud),
            sorted(set(stored) - set(cloud)),
            [key for key in PUSH_ONLY_DPS if key not in self._cached_data],
        )

    @property
    def is_data_fresh(self) -> bool:
        """Check if data is considered fresh (not stale).
        
        FIXED: Added data freshness check to help entities determine availability.
        """
        time_since_update = time.time() - self._last_successful_update
        return time_since_update < self.DATA_STALENESS_THRESHOLD

    def handle_new_dps(self, new_dps: dict, async_set_updated_data_upon_change: bool = False):
        """Process new DPS data from the device.
        
        FIXED: Improved data merging to preserve state during updates.
        """
        # FIXED: Start with cached data to preserve values during partial updates
        existing_dps = (self._cached_data or {}).copy()
        
        # Update with current coordinator data
        if self.data:
            existing_dps.update(self.data)

        # FIXED: Receiving data at all proves the device is communicating -
        # keep freshness alive even when values are unchanged. Previously an
        # unchanged poll skipped this, eventually tripping the staleness logic.
        if new_dps:
            self._last_successful_update = time.time()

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
                self.handle_new_dps(dict(message.payload["dps"]), async_set_updated_data_upon_change=True)
        except Exception as e:
            logger.warning(f"Error handling Tuya message: {e}")

    async def _async_update_data(self):
        """Fetch data from the device.
        
        FIXED: Improved error handling and data preservation during failures.
        """
        try:
            # note: this will call the tuya message handler above
            # which will in turn call handle_tuya_message and may cause an extra update to the state machine
            dps = dict((await self.tuya_client.async_get()) or {})

            # Initial DPS discovery logging
            if dps and not self.data:
                logger.info("=== Initial Eufy Robovac DPS Discovery ===")
                logger.info("Device ID: %s", self.tuya_client.device_id)
                logger.info("Total DPS found: %d", len(dps))
                for dps_id, value in sorted(dps.items(), key=lambda x: int(x[0]) if x[0].isdigit() else 999):
                    logger.info("  DPS %s: %s (type: %s)", dps_id, value, type(value).__name__)
                logger.info("=== End Initial Discovery ===")

            result = self.handle_new_dps(dps)
            
            # Update success timestamp
            if result:
                self._last_successful_update = time.time()
            
            return result
            
        except Exception as e:
            logger.warning(f"Failed to get data from device: {e}")
            
            # FIXED: Return cached data if available instead of raising error
            # This prevents entities from going unavailable during brief network issues
            if self._cached_data and self.is_data_fresh:
                logger.info("Using cached data due to update failure")
                return self._cached_data
            
            # If data is stale, raise error to mark entities as unavailable
            raise UpdateFailed(f"Failed to get data from device: {e}")

    async def async_shutdown(self):
        """Shutdown the coordinator and cleanup.
        
        FIXED: Added proper cleanup method.
        """
        try:
            if hasattr(self.tuya_client, 'async_shutdown'):
                await self.tuya_client.async_shutdown()
            else:
                await self.tuya_client.async_disconnect()
        except Exception as e:
            logger.warning(f"Error during shutdown: {e}")
