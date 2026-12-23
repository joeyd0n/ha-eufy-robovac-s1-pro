import logging
from typing import Any
import asyncio
import base64
import time
from enum import Enum

from homeassistant.components.vacuum import (
    StateVacuumEntity,
    VacuumEntityFeature,
    VacuumActivity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

try:
    from homeassistant.components.vacuum import Segment  # Home Assistant 2026.3+
except ImportError:
    Segment = None

from .const import CONF_COORDINATOR, CONF_DISCOVERED_DEVICES, CONF_MAP, DOMAIN

logger = logging.getLogger(__name__)


# S1 Pro actual fan speed mappings (from app testing)
HA_TO_EUFY_FAN_SPEED_MAP = {
    "Quiet": ("gentle", "Quiet"),      # DPS 9: gentle, DPS 158: Quiet
    "Standard": ("normal", "Standard"), # DPS 9: normal, DPS 158: Standard  
    "Turbo": ("strong", "Turbo"),      # DPS 9: strong, DPS 158: Turbo
    "Maximum": ("max", "Max")           # DPS 9: max, DPS 158: Max
}

# Reverse mapping for display
EUFY_TO_HA_FAN_SPEED_MAP = {
    "gentle": "Quiet",
    "normal": "Standard",
    "strong": "Turbo",
    "max": "Maximum",
    "Quiet": "Quiet",
    "Standard": "Standard",
    "Turbo": "Turbo",
    "Max": "Maximum",
    "middle": "Standard",  # Fallback
}

# S1 Pro Command definitions for DPS 152 (from actual app logs)
S1_PRO_COMMANDS = {
    "start": "AA==",        # 掃除開始
    "cleaning": "AggO",     # 掃除中
    "pause": "AggN",        # 一時停止
    "return": "AggG",       # ステーション帰還
}


class RobovacState(Enum):
    """ロボット掃除機の状態定義"""
    CLEANING = "cleaning"
    PAUSED = "paused"
    RETURNING = "returning"
    DOCKED = "docked"
    ERROR = "error"
    UNKNOWN = "unknown"


def decode_varint(data: bytes, pos: int) -> tuple[int, int]:
    """Decode a protobuf varint starting at pos. Returns (value, next_pos)."""
    value = 0
    shift = 0
    while pos < len(data):
        byte = data[pos]
        value |= (byte & 0x7F) << shift
        pos += 1
        if not (byte & 0x80):
            return value, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")
    raise ValueError("truncated varint")


def parse_protobuf_fields(data: bytes) -> dict[int, list]:
    """Best-effort protobuf field walk.

    Returns {field_number: [values]} where values are ints (wire type 0)
    or bytes (wire types 1, 2, 5). Raises ValueError on malformed data.
    """
    fields: dict[int, list] = {}
    pos = 0
    while pos < len(data):
        tag, pos = decode_varint(data, pos)
        field_no = tag >> 3
        wire = tag & 0x07
        if field_no == 0 or field_no > 536870911:
            raise ValueError(f"invalid field number {field_no}")
        if wire == 0:
            val, pos = decode_varint(data, pos)
        elif wire == 1:
            if pos + 8 > len(data):
                raise ValueError("truncated fixed64")
            val = data[pos:pos + 8]
            pos += 8
        elif wire == 2:
            length, pos = decode_varint(data, pos)
            if pos + length > len(data):
                raise ValueError("truncated length-delimited field")
            val = data[pos:pos + length]
            pos += length
        elif wire == 5:
            if pos + 4 > len(data):
                raise ValueError("truncated fixed32")
            val = data[pos:pos + 4]
            pos += 4
        else:
            raise ValueError(f"unsupported wire type {wire}")
        fields.setdefault(field_no, []).append(val)
    return fields


# DPS 153 WorkStatus: field 2 (varint) is the robot state enum.
# Values confirmed against captured payloads: 3=charging, 5=cleaning,
# 7=go_home, 9=station/mop operations. Remaining values follow the
# Eufy WorkStatus enum used by the S1 series.
EUFY_WORKSTATE_MAP = {
    0: (RobovacState.DOCKED, "standby"),
    1: (RobovacState.DOCKED, "sleeping"),
    2: (RobovacState.ERROR, "fault"),
    3: (RobovacState.DOCKED, "charging"),
    4: (RobovacState.CLEANING, "mapping"),
    5: (RobovacState.CLEANING, "cleaning"),
    6: (RobovacState.CLEANING, "remote_control"),
    7: (RobovacState.RETURNING, "returning"),
    8: (RobovacState.CLEANING, "cruising"),
    9: (RobovacState.DOCKED, "mop_operations"),
}


def _first_varint(fields: dict[int, list], field_no: int) -> int | None:
    """Return the first wire-type-0 value of a field, if any."""
    for val in fields.get(field_no, []):
        if isinstance(val, int):
            return val
    return None


def _has_submessage(fields: dict[int, list], field_no: int) -> bool:
    """Return True if the field is present as a length-delimited value."""
    return any(isinstance(val, bytes) for val in fields.get(field_no, []))


def _decode_dps153_protobuf(decoded: bytes) -> tuple["RobovacState", str] | None:
    """Structural (protobuf) decode of DPS 153.

    The payload is a length-prefixed protobuf message:
        byte[0]           = length of the remaining message
        byte[1:]          = WorkStatus protobuf
    Key fields:
        field 1 (bytes)   = active cleaning-session submessage (empty when idle;
                            non-empty during a session, INCLUDING temporary
                            return and mid-clean mop washing — this is what
                            shifts all subsequent byte offsets)
        field 2 (varint)  = state enum (see EUFY_WORKSTATE_MAP)
        field 3 (varint)  = play/charge sub-state (2 = paused when cleaning,
                            2 = fully charged when charging)
        state 9 subfields = station activity: field 3 (bytes) = mop drying,
                            field 7 (bytes) = mop washing, field 31 (bytes) =
                            dust collecting
    Returns None if the payload cannot be parsed as protobuf, so the caller
    can fall back to legacy byte-pattern matching.
    """
    candidates = []
    # Preferred layout: 1-byte length prefix, protobuf starts at offset 1
    if len(decoded) >= 2 and decoded[0] == len(decoded) - 1:
        candidates.append(decoded[1:])
    # Fallbacks: message starts at offset 1 with a stale/odd prefix, or at 0
    if len(decoded) >= 2:
        candidates.append(decoded[1:])
    candidates.append(decoded)

    fields = None
    for candidate in candidates:
        if not candidate:
            continue
        try:
            parsed = parse_protobuf_fields(candidate)
        except ValueError:
            continue
        if 2 in parsed and _first_varint(parsed, 2) is not None:
            fields = parsed
            break
        if fields is None:
            fields = parsed

    if fields is None:
        return None

    state_value = _first_varint(fields, 2)
    if state_value is None:
        # No state field at all — an empty/attribute-only report. Treat as
        # standby rather than guessing an activity.
        return RobovacState.DOCKED, "standby"

    if state_value not in EUFY_WORKSTATE_MAP:
        logger.info(
            "DPS 153 reported unmapped state value %s (payload: %s) - "
            "please report this so it can be mapped",
            state_value,
            decoded.hex(" "),
        )
        return RobovacState.UNKNOWN, f"state_{state_value}"

    state, substatus = EUFY_WORKSTATE_MAP[state_value]
    sub_flag = _first_varint(fields, 3)

    if state_value == 5 and sub_flag == 2:
        return RobovacState.PAUSED, "paused"

    if state_value == 3 and sub_flag == 2:
        return RobovacState.DOCKED, "fully_charged"

    if state_value == 9:
        substatus = _decode_station_activity(fields, decoded)

    return state, substatus


# Station activity submessages under state 9 (field number -> substatus).
#
# FIXED: field 7 was previously mapped to mop_washing and field 3 to
# mop_drying (inherited from the legacy 0x3a / 0x1a byte tags). Field
# tag 0x3a IS field 7 and 0x1a IS field 3, so the tags were read
# correctly - but the two ACTIVITIES were transposed: the sensor reported
# "Washing Mop" while the robot was drying. The assignment below is
# corrected so field 7 = drying.
#
# Confidence:
#   31 - confirmed (dust collection)
#    7 - confirmed drying (observed: app "Drying Mop" -> field 7 present)
#    3 - inferred washing by transposition; confirm during a real wash
STATION_ACTIVITY_FIELDS = {
    31: "dust_collecting",
    7: "mop_drying",
    3: "mop_washing",
}

# Precedence when more than one activity submessage is present.
STATION_ACTIVITY_PRECEDENCE = [31, 7, 3]


def get_station_activity_fields(fields: dict[int, list]) -> list[int]:
    """Return the length-delimited field numbers present in a state-9 message.

    Used for diagnostics: the water-related station activities ("Adding
    Water" / "Removing Dirty Water") use submessages we have not mapped
    yet, so exposing the raw field numbers lets them be identified from a
    single capture instead of guessed.
    """
    return sorted(
        field_no
        for field_no, values in fields.items()
        if field_no not in (1, 2, 3) or field_no in STATION_ACTIVITY_FIELDS
        for value in values
        if isinstance(value, bytes)
    )


def _decode_station_activity(fields: dict[int, list], decoded: bytes) -> str:
    """Resolve the concrete station activity for state 9.

    Returns a mapped substatus when the activity submessage is known, or
    "station_activity" when it is not - deliberately NOT the old
    "mop_operations", which read as a definite mop action and was shown
    while the robot was actually adding or draining water.
    """
    present = [
        field_no
        for field_no in STATION_ACTIVITY_PRECEDENCE
        if _has_submessage(fields, field_no)
    ]

    if len(present) > 1:
        logger.info(
            "DPS 153 state 9 has multiple activity submessages %s - "
            "using %s by precedence (payload: %s)",
            present,
            STATION_ACTIVITY_FIELDS[present[0]],
            decoded.hex(" "),
        )

    if present:
        return STATION_ACTIVITY_FIELDS[present[0]]

    # Unmapped station activity (water fill / dirty-water drain / other).
    # Log the field signature so it can be mapped precisely.
    signature = get_station_activity_fields(fields)
    logger.info(
        "DPS 153 state 9 with unmapped station activity - present fields: %s "
        "(payload: %s). Please report this together with the status shown in "
        "the Eufy app so it can be mapped.",
        signature,
        decoded.hex(" "),
    )
    return "station_activity"


def decode_dps153_to_state(dps153_value: str) -> tuple[RobovacState, str]:
    """Decode DPS 153 (base64 protobuf) into (RobovacState, substatus).

    FIXED: DPS 153 is a length-prefixed protobuf message, previously matched
    with fixed byte offsets. Those offsets only line up while the field-1
    cleaning-session submessage is EMPTY. During temporary return, mid-clean
    mop washing, and similar composite states the session submessage is
    populated, every offset shifts, and the old matcher returned UNKNOWN —
    which froze vacuum.activity on stale fallbacks and pinned
    sensor.running_status to "Unknown".

    The decoder now walks the protobuf fields structurally (offset-proof),
    with the legacy byte-pattern matcher retained only as a fallback for
    payloads that fail to parse as protobuf.
    """
    try:
        if isinstance(dps153_value, str):
            decoded = base64.b64decode(dps153_value)
        else:
            decoded = bytes(dps153_value)

        if len(decoded) < 2:
            logger.debug("dps153 data too short: %d bytes", len(decoded))
            return RobovacState.UNKNOWN, "unknown"

        logger.debug(
            "dps153 decoded (%d bytes): %s", len(decoded), decoded.hex(" ")
        )

        # Primary: structural protobuf decode (offset independent)
        result = _decode_dps153_protobuf(decoded)
        if result is not None:
            return result

        # Fallback: legacy fixed-offset byte patterns
        return _decode_dps153_legacy(decoded)

    except Exception as e:
        logger.error(f"Error decoding dps153: {e}", exc_info=True)
        return RobovacState.UNKNOWN, "error"


def _decode_dps153_legacy(decoded: bytes) -> tuple[RobovacState, str]:
    """Legacy fixed-offset pattern matching, kept as a last-resort fallback."""
    if len(decoded) < 3:
        return RobovacState.UNKNOWN, "unknown"

    byte1 = decoded[1]
    byte2 = decoded[2]

    if byte1 == 0x0A and byte2 == 0x00 and len(decoded) >= 5:
        byte3 = decoded[3]
        byte4 = decoded[4]
        if byte3 == 0x10 and byte4 == 0x05:
            if len(decoded) >= 7 and decoded[6] == 0x02:
                return RobovacState.PAUSED, "paused"
            return RobovacState.CLEANING, "cleaning"
        if byte3 == 0x10 and byte4 == 0x09:
            return RobovacState.DOCKED, _get_docked_substatus(decoded)

    if byte1 == 0x10 and byte2 == 0x07:
        return RobovacState.RETURNING, "returning"

    if byte1 == 0x10:
        return RobovacState.DOCKED, _get_docked_substatus(decoded)

    logger.info(
        "Unknown dps153 pattern: len=%d, bytes=%s", len(decoded), decoded.hex(" ")
    )
    return RobovacState.UNKNOWN, "unknown"


def _get_docked_substatus(decoded: bytes) -> str:
    """Legacy docked substatus detection (fixed offsets, fallback only)."""
    if len(decoded) < 3:
        return "unknown"

    byte1 = decoded[1]
    byte2 = decoded[2]

    if byte1 == 0x10:
        if byte2 == 0x03:
            if len(decoded) >= 5:
                if decoded[4] == 0x00:
                    return "charging"
                elif decoded[4] == 0x02:
                    return "fully_charged"
            return "charging"

        elif byte2 == 0x09:
            if len(decoded) >= 4:
                byte3 = decoded[3]
                if byte3 == 0xFA:
                    return "dust_collecting"
                elif byte3 == 0x1A:
                    return "mop_drying"
                elif byte3 == 0x3A:
                    return "mop_washing"
            return "mop_operations"

    if byte1 == 0x0A and byte2 == 0x00:
        if len(decoded) >= 5 and decoded[3] == 0x10 and decoded[4] == 0x09:
            if len(decoded) >= 12 and decoded[11] == 0x3A:
                return "mop_washing_pre"
            return "water_refilling"

    return "idle"


# サブステータスの人間が読める説明文
SUBSTATUS_DESCRIPTIONS = {
    "charging": "Charging",
    "fully_charged": "Fully Charged",
    "dust_collecting": "Collecting Dust",
    "water_refilling": "Refilling Water",
    "mop_washing_pre": "Pre-washing Mop",
    "mop_washing": "Washing Mop",
    "mop_drying": "Drying Mop",
    "dirty_water_removal": "Removing Dirty Water",
    # FIXED: replaces "mop_operations" - the old label asserted a mop action
    # while the robot was actually adding water / removing dirty water.
    "station_activity": "Station Activity",
    "mop_operations": "Station Activity",
    "cleaning": "Cleaning",
    "paused": "Paused",
    "returning": "Returning to Dock",
    "idle": "Idle",
    "standby": "Standby",
    "sleeping": "Sleeping",
    "fault": "Fault",
    "mapping": "Mapping",
    "remote_control": "Remote Control",
    "cruising": "Cruising",
    "unknown": "Unknown",
    "error": "Error",
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_devices: AddEntitiesCallback,
) -> None:
    discovered_devices = hass.data[DOMAIN][config_entry.entry_id][CONF_DISCOVERED_DEVICES]

    logger.debug("Got discovered devices: %s", discovered_devices)

    return async_add_devices(
        [RobovacVacuum(props[CONF_COORDINATOR], props[CONF_MAP]) for device_id, props in discovered_devices.items()]
    )


class RobovacVacuum(CoordinatorEntity, StateVacuumEntity):

    _attr_name = "Eufy RoboVac S1 Pro"
    _attr_supported_features = (
        VacuumEntityFeature.PAUSE
        | VacuumEntityFeature.RETURN_HOME
        | VacuumEntityFeature.START
        | VacuumEntityFeature.STATE
        | VacuumEntityFeature.FAN_SPEED
        | VacuumEntityFeature.SEND_COMMAND
    )
    if Segment is not None:
        _attr_supported_features |= VacuumEntityFeature.CLEAN_AREA

    def __init__(self, coordinator, robot_map):
        super().__init__(coordinator)
        self._map = robot_map
        self._last_command = None
        self._last_command_time = 0
        self._was_paused = False  # 一時停止状態を記憶
        self._substatus = None  # サブステータスを保持
        self._detected_state = None  # 判定された状態を保持
        self._last_known_activity = None  # FIXED: Cache last known activity

    # Seconds after sending a command during which the DPS 152/5 command
    # echoes may be used for optimistic state. Beyond this window they are
    # stale (they retain the last written value indefinitely).
    COMMAND_ECHO_WINDOW = 30

    def _mark_command_sent(self, command: str | None = None) -> None:
        """Record that we just sent a command (starts the echo window)."""
        self._last_command = command
        self._last_command_time = time.monotonic()

    def _within_command_echo_window(self) -> bool:
        """True if a command was sent recently enough to trust DPS 152/5."""
        if not self._last_command_time:
            return False
        return (time.monotonic() - self._last_command_time) < self.COMMAND_ECHO_WINDOW

    @property
    def icon(self) -> str:
        if self.activity == VacuumActivity.ERROR:
            return "mdi:robot-vacuum-alert"
        return "mdi:robot-vacuum"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.unique_id)},
            manufacturer="Eufy",
            name="Eufy RoboVac S1 Pro",
            model="RoboVac S1 Pro (T2080)",
        )

    @property
    def unique_id(self) -> str:
        return self.coordinator.tuya_client.device_id

    @property
    def available(self) -> bool:
        """Return if entity is available.
        
        FIXED: Use the Tuya device's availability check which includes grace period.
        """
        if hasattr(self.coordinator.tuya_client, 'is_available'):
            return self.coordinator.tuya_client.is_available
        # Fallback for older tuya.py
        return self.coordinator.data is not None

    @property
    def activity(self) -> VacuumActivity | None:
        """Return the current activity of the vacuum.
        
        FIXED: Improved state detection with better fallback logic.
        """
        if not self.coordinator.data:
            # FIXED: Return last known activity if data is temporarily unavailable
            if self._last_known_activity is not None:
                logger.debug(f"Data unavailable, using cached activity: {self._last_known_activity}")
                return self._last_known_activity
            return None
            
        # S1 Pro status detection based on actual DPS values
        dps6 = self.coordinator.data.get("6", 0)      # Status indicator 1
        dps153 = self.coordinator.data.get("153", "")  # Actual status indicator (most reliable)
        
        logger.debug(f"Activity check - DPS 6: {dps6}, DPS 153: {dps153}")
        
        # Error detection
        if isinstance(dps6, int) and dps6 >= 100:
            self._detected_state = RobovacState.ERROR
            self._substatus = "error"
            self._last_known_activity = VacuumActivity.ERROR
            return VacuumActivity.ERROR
        
        # Check DPS 153 status using improved pattern-based detection
        if dps153:
            detected_state, substatus = decode_dps153_to_state(dps153)
            
            # 判定結果を保持
            self._detected_state = detected_state
            self._substatus = substatus
            
            logger.debug(f"Detected state: {detected_state.value}, substatus: {substatus}")
            
            # 状態に応じたフラグ更新と値の返却
            if detected_state == RobovacState.CLEANING:
                self._was_paused = False
                self._last_known_activity = VacuumActivity.CLEANING
                return VacuumActivity.CLEANING
            elif detected_state == RobovacState.PAUSED:
                self._was_paused = True
                self._last_known_activity = VacuumActivity.PAUSED
                return VacuumActivity.PAUSED
            elif detected_state == RobovacState.RETURNING:
                self._was_paused = False
                self._last_known_activity = VacuumActivity.RETURNING
                return VacuumActivity.RETURNING
            elif detected_state == RobovacState.DOCKED:
                self._was_paused = False
                self._last_known_activity = VacuumActivity.DOCKED
                return VacuumActivity.DOCKED
            elif detected_state == RobovacState.ERROR:
                self._last_known_activity = VacuumActivity.ERROR
                return VacuumActivity.ERROR
            # FIXED: For UNKNOWN state, fall through to DPS 152/6/7 detection
            # instead of immediately returning IDLE
        
        # FIXED: Fallback for when DPS 153 is missing or decodes to UNKNOWN.
        #
        # Ordering matters here. DPS 152 and DPS 5 are COMMAND echoes: they
        # retain the last command written (often by this integration itself),
        # not what the robot is currently doing. Trusting them unconditionally
        # is what froze the entity on "cleaning" whenever DPS 153 decoded to
        # UNKNOWN. They are now only used as a short optimistic window right
        # after we sent a command; device-reported DPS 6/7 always wins.
        dps152 = self.coordinator.data.get("152", "")
        dps7 = self.coordinator.data.get("7", 0)
        dps5 = self.coordinator.data.get("5", "")  # Mode indicator (command echo)

        logger.debug(
            f"Fallback to DPS 6/7 (152/5 echo-limited) - DPS 152: {dps152}, "
            f"DPS 5: {dps5}, DPS 6: {dps6}, DPS 7: {dps7}"
        )

        # 1) Device-reported DPS 6/7 combination (actual state)
        if dps6 == 2 and dps7 == 3:
            self._was_paused = False
            self._last_known_activity = VacuumActivity.CLEANING
            return VacuumActivity.CLEANING
        elif dps6 == 3 and dps7 == 4:
            self._was_paused = True
            self._last_known_activity = VacuumActivity.PAUSED
            return VacuumActivity.PAUSED
        elif dps6 == 1 and dps7 == 2:
            self._was_paused = False
            self._last_known_activity = VacuumActivity.RETURNING
            return VacuumActivity.RETURNING
        elif dps6 == 0 and dps7 == 0:
            battery = self.coordinator.data.get("8", 0)
            if battery >= 95:
                self._last_known_activity = VacuumActivity.DOCKED
                return VacuumActivity.DOCKED
            else:
                self._last_known_activity = VacuumActivity.IDLE
                return VacuumActivity.IDLE

        # 2) Command echoes (DPS 152 / DPS 5), only within the optimistic
        #    window after WE sent a command
        if self._within_command_echo_window():
            if dps152 in (S1_PRO_COMMANDS["cleaning"], "AggO"):
                self._was_paused = False
                self._last_known_activity = VacuumActivity.CLEANING
                return VacuumActivity.CLEANING
            elif dps152 in (S1_PRO_COMMANDS["pause"], "AggN"):
                self._was_paused = True
                self._last_known_activity = VacuumActivity.PAUSED
                return VacuumActivity.PAUSED
            elif dps152 in (S1_PRO_COMMANDS["return"], "AggG"):
                self._was_paused = False
                self._last_known_activity = VacuumActivity.RETURNING
                return VacuumActivity.RETURNING

            if isinstance(dps5, str):
                dps5_lower = dps5.lower()
                if dps5_lower in ["smart", "auto", "room", "spot", "edge"]:
                    self._was_paused = False
                    self._last_known_activity = VacuumActivity.CLEANING
                    return VacuumActivity.CLEANING
                elif dps5_lower == "pause":
                    self._was_paused = True
                    self._last_known_activity = VacuumActivity.PAUSED
                    return VacuumActivity.PAUSED
                elif dps5_lower in ["charge", "goto_charge"]:
                    self._was_paused = False
                    self._last_known_activity = VacuumActivity.RETURNING
                    return VacuumActivity.RETURNING

        # 3) Bounded cache: only when DPS 153 reported a real-but-unmapped
        #    state value (the robot IS doing something we can't name yet).
        #    Previously the cache applied unconditionally, which pinned the
        #    entity to a stale activity indefinitely.
        if (
            self._last_known_activity is not None
            and isinstance(self._substatus, str)
            and self._substatus.startswith("state_")
        ):
            logger.debug(
                f"DPS 153 state unmapped ({self._substatus}), "
                f"keeping cached activity: {self._last_known_activity}"
            )
            return self._last_known_activity

        # デフォルト
        self._last_known_activity = VacuumActivity.IDLE
        return VacuumActivity.IDLE

    def _battery_percentage(self) -> int | None:
        """Return the battery level as a percentage.

        Newer Home Assistant versions dropped battery support from vacuum
        entities, so this is only mirrored as a state attribute.
        """
        if self.coordinator.data:
            # S1 Pro uses DPS 8 for battery level (confirmed from logs)
            value = self.coordinator.data.get("8")
            if value is not None:
                try:
                    battery = int(value)
                    if 0 <= battery <= 100:
                        return battery
                except (ValueError, TypeError):
                    pass
            
            # Fallback to DPS 163
            value = self.coordinator.data.get("163")
            if value is not None:
                try:
                    battery = int(value)
                    if 0 <= battery <= 100:
                        return battery
                except (ValueError, TypeError):
                    pass
        return None

    @property
    def state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the vacuum."""
        attrs = super().state_attributes or {}
        
        if self.coordinator.data:
            # Only include essential attributes for end users
            if error_code := self.error_code:
                attrs["error_code"] = error_code

            if (battery := self._battery_percentage()) is not None:
                attrs["battery_level"] = battery
            
        return attrs
    
    def _is_running(self) -> bool:
        """Check if vacuum is actually running based on multiple indicators."""
        if self.coordinator.data:
            dps153 = self.coordinator.data.get("153", "")
            
            # Check DPS 153 first (most reliable)
            if dps153:
                detected_state, _ = decode_dps153_to_state(dps153)
                return detected_state == RobovacState.CLEANING
            
            # Fallback to DPS 152 if DPS 153 is not available
            dps152 = self.coordinator.data.get("152", "")
            if dps152 == S1_PRO_COMMANDS["cleaning"] or dps152 == "AggO":
                return True
            
            # FIXED: Also check DPS 5 mode
            dps5 = self.coordinator.data.get("5", "")
            if isinstance(dps5, str) and dps5.lower() in ["smart", "auto", "room", "spot", "edge"]:
                return True
            
            # Final fallback to DPS 6/7
            dps6 = self.coordinator.data.get("6", 0)
            dps7 = self.coordinator.data.get("7", 0)
            return (dps6 == 2 and dps7 == 3)
                
        return False

    @property
    def error_code(self) -> str | None:
        """Return error code if any."""
        if self.coordinator.data:
            # Check if DPS 6 has an error value (high numbers)
            error_code = self.coordinator.data.get("6")
            if isinstance(error_code, int) and error_code >= 100:
                return str(error_code)
        return None

    @property
    def fan_speed(self) -> str | None:
        """Return the current fan speed."""
        if self.coordinator.data:
            # Check DPS 9 first (primary)
            raw_speed = self.coordinator.data.get("9")
            if raw_speed and raw_speed in EUFY_TO_HA_FAN_SPEED_MAP:
                return EUFY_TO_HA_FAN_SPEED_MAP[raw_speed]
            
            # Check DPS 158 as fallback
            raw_speed = self.coordinator.data.get("158")
            if raw_speed and raw_speed in EUFY_TO_HA_FAN_SPEED_MAP:
                return EUFY_TO_HA_FAN_SPEED_MAP[raw_speed]
        return None

    @property
    def fan_speed_list(self) -> list[str]:
        """Get the list of available fan speeds."""
        return ["Quiet", "Standard", "Turbo", "Maximum"]

    async def _send_command(self, command: str) -> None:
        """Send command via DPS 152."""
        try:
            logger.info(f"Sending command via DPS 152: {command}")
            
            # Store last command (also opens the DPS 152/5 echo window)
            self._mark_command_sent(command)
            
            # Send command to DPS 152
            await self.coordinator.tuya_client.async_set({"152": command})
            
            # Wait for response
            await asyncio.sleep(0.5)
            
            # Also set appropriate mode for consistency
            if command == S1_PRO_COMMANDS["start"]:
                await self.coordinator.tuya_client.async_set({"5": "smart"})
            elif command == S1_PRO_COMMANDS["pause"]:
                await self.coordinator.tuya_client.async_set({"5": "pause"})
            elif command == S1_PRO_COMMANDS["return"]:
                await self.coordinator.tuya_client.async_set({"5": "charge"})
            
            # Wait and refresh state
            await asyncio.sleep(1.0)
            await self.coordinator.async_request_refresh()
            
        except Exception as e:
            logger.error(f"Failed to send command: {e}")
            raise

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the vacuum on and start cleaning.
        
        This sends the start command followed by cleaning confirmation.
        The S1 Pro requires both commands for reliable start.
        """
        logger.info("Starting vacuum cleaning")
        
        try:
            # Clear pause state
            self._was_paused = False
            self._mark_command_sent(S1_PRO_COMMANDS["start"])
            
            # Send start command (AA==)
            await self.coordinator.tuya_client.async_set({"152": S1_PRO_COMMANDS["start"]})
            await asyncio.sleep(0.5)
            
            # Set mode to smart cleaning
            await self.coordinator.tuya_client.async_set({"5": "smart"})
            await asyncio.sleep(1.0)
            
            # Send cleaning command to confirm (AggO)
            await self.coordinator.tuya_client.async_set({"152": S1_PRO_COMMANDS["cleaning"]})
            await asyncio.sleep(0.5)
            
            # Refresh state
            await self.coordinator.async_request_refresh()
            
            # Verify start
            if self._is_running():
                logger.info("Vacuum started successfully")
            else:
                logger.warning("Vacuum may not have started properly - check device")
                
        except Exception as e:
            logger.error(f"Failed to start vacuum: {e}")
            raise

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the vacuum off."""
        logger.info("Stopping vacuum")
        await self.async_pause()  # For S1 Pro, stop = pause

    async def async_start(self) -> None:
        """Start or resume cleaning.
        
        This method handles both starting a new cleaning session and resuming
        from a paused state. The S1 Pro requires different commands for each:
        - New start: Send start command (AA==) followed by cleaning command (AggO)
        - Resume: Send only cleaning command (AggO)
        """
        logger.debug("Starting/resuming cleaning")
        
        # Check current state from multiple sources
        activity = self.activity
        current_dps152 = self.coordinator.data.get("152", "") if self.coordinator.data else ""
        current_dps153 = self.coordinator.data.get("153", "") if self.coordinator.data else ""
        current_dps5 = self.coordinator.data.get("5", "") if self.coordinator.data else ""
        
        # Determine if we're in a paused state using multiple indicators
        is_paused_by_dps153 = False
        if current_dps153:
            detected_state, _ = decode_dps153_to_state(current_dps153)
            is_paused_by_dps153 = (detected_state == RobovacState.PAUSED)
        
        is_paused_by_dps5 = isinstance(current_dps5, str) and current_dps5.lower() == "pause"
        is_paused_by_dps152 = current_dps152 in [S1_PRO_COMMANDS["pause"], "AggN"]
        
        # Check if we should resume from pause
        should_resume = (
            activity == VacuumActivity.PAUSED or 
            self._was_paused or 
            is_paused_by_dps153 or
            is_paused_by_dps5 or
            is_paused_by_dps152
        )
        
        logger.debug(
            f"Pause detection - activity: {activity}, _was_paused: {self._was_paused}, "
            f"dps153_paused: {is_paused_by_dps153}, dps5_paused: {is_paused_by_dps5}, "
            f"dps152_paused: {is_paused_by_dps152}"
        )
        
        if should_resume:
            # Resume from pause - send cleaning command only
            logger.info("Resuming from pause - sending cleaning command")
            
            try:
                # Send cleaning command to resume
                self._mark_command_sent(S1_PRO_COMMANDS["cleaning"])
                await self.coordinator.tuya_client.async_set({"152": S1_PRO_COMMANDS["cleaning"]})
                await asyncio.sleep(0.3)
                
                # Also update DPS 5 to indicate active cleaning
                await self.coordinator.tuya_client.async_set({"5": "smart"})
                await asyncio.sleep(0.5)
                
                # Clear pause flag
                self._was_paused = False
                
                # Refresh state
                await self.coordinator.async_request_refresh()
                
                logger.info("Resume command sent successfully")
            except Exception as e:
                logger.error(f"Failed to resume cleaning: {e}")
                raise
        else:
            # New cleaning session
            logger.info("Starting new cleaning session")
            await self.async_turn_on()

    async def async_pause(self) -> None:
        """Pause the vacuum.
        
        Sends pause command to DPS 152 and updates DPS 5 mode.
        The vacuum will stop in place and remember its position for resume.
        """
        logger.debug("Pausing vacuum")
        
        # Check if already paused
        if self.activity == VacuumActivity.PAUSED:
            logger.info("Vacuum is already paused")
            return
        
        try:
            # Set pause flag first (optimistic update)
            self._was_paused = True
            self._mark_command_sent(S1_PRO_COMMANDS["pause"])
            
            # Send pause command to DPS 152
            await self.coordinator.tuya_client.async_set({"152": S1_PRO_COMMANDS["pause"]})
            await asyncio.sleep(0.3)
            
            # Also update DPS 5 to pause mode
            await self.coordinator.tuya_client.async_set({"5": "pause"})
            await asyncio.sleep(0.5)
            
            # Refresh state
            await self.coordinator.async_request_refresh()
            
            logger.info("Vacuum paused successfully")
        except Exception as e:
            logger.error(f"Failed to pause vacuum: {e}")
            self._was_paused = False  # Reset on error
            raise

    async def async_stop(self, **kwargs: Any) -> None:
        """Stop the vacuum - S1 Pro doesn't have stop, using pause instead."""
        logger.debug("Stop requested - using pause for S1 Pro")
        await self.async_pause()

    async def async_return_to_base(self, **kwargs: Any) -> None:
        """Return vacuum to base/dock.
        
        Sends the return command to DPS 152 and updates mode to charge.
        """
        logger.debug("Returning to base")
        
        try:
            # Clear pause state
            self._was_paused = False
            self._mark_command_sent(S1_PRO_COMMANDS["return"])
            
            # Send return command (AggG)
            await self.coordinator.tuya_client.async_set({"152": S1_PRO_COMMANDS["return"]})
            await asyncio.sleep(0.3)
            
            # Set mode to charge
            await self.coordinator.tuya_client.async_set({"5": "charge"})
            await asyncio.sleep(0.5)
            
            # Refresh state
            await self.coordinator.async_request_refresh()
            
            logger.info("Return to base command sent successfully")
        except Exception as e:
            logger.error(f"Failed to return to base: {e}")
            raise

    async def async_send_command(self, command: str, params: dict | list | None = None, **kwargs: Any) -> None:
        """Support `room_clean` with params `{rooms: [names or ids]}`."""
        if command != "room_clean":
            raise ServiceValidationError(f"Unsupported command '{command}'. Use room_clean.")
        rooms = params.get("rooms") if isinstance(params, dict) else None
        if not isinstance(rooms, list):
            raise ServiceValidationError("room_clean needs params with a list of rooms")
        await self._map.async_clean_rooms(rooms)

    async def async_get_segments(self) -> list:
        """Return the rooms for Home Assistant's own area cleaning."""
        return [Segment(id=str(room_id), name=name) for room_id, name in self._map.rooms.items()]

    async def async_clean_segments(self, segment_ids: list[str], **kwargs: Any) -> None:
        """Clean the rooms behind the areas picked in Home Assistant."""
        await self._map.async_clean_rooms(segment_ids)

    async def async_clean_spot(self, **kwargs: Any) -> None:
        """Perform a spot clean-up - Not supported on S1 Pro."""
        logger.info("Spot cleaning is not supported on S1 Pro - ignoring request")
        # Do nothing, but don't raise an error for compatibility

    async def async_locate(self, **kwargs: Any) -> None:
        """Locate the vacuum (make it beep) - Not supported on S1 Pro."""
        logger.info("Locate function is not supported on S1 Pro - ignoring request")
        # Do nothing, but don't raise an error for compatibility

    async def async_set_fan_speed(self, fan_speed: str, **kwargs: Any) -> None:
        """Set the vacuum's fan speed (suction power).
        
        The S1 Pro uses both DPS 9 (internal) and DPS 158 (display) for fan speed.
        Valid speeds: Quiet, Standard, Turbo, Maximum
        """
        if fan_speed not in HA_TO_EUFY_FAN_SPEED_MAP:
            logger.error(f"Invalid fan speed: {fan_speed}. Valid options: {list(HA_TO_EUFY_FAN_SPEED_MAP.keys())}")
            return
            
        logger.info(f"Setting fan speed to {fan_speed}")
        
        try:
            dps9_value, dps158_value = HA_TO_EUFY_FAN_SPEED_MAP[fan_speed]
            
            # Set both DPS values for S1 Pro (for compatibility with different firmware)
            await self.coordinator.tuya_client.async_set({
                "9": dps9_value,
                "158": dps158_value
            })
            
            await asyncio.sleep(0.5)
            
            # Refresh state
            await self.coordinator.async_request_refresh()
            
            logger.info(f"Fan speed set to {fan_speed} successfully")
        except Exception as e:
            logger.error(f"Failed to set fan speed: {e}")
            raise
