"""Protocole binaire Raw HID v1 (ADR-0033), côté compagnon PC.

Le firmware Clavicore (`clavicore/firmware/clavier/src/bridge_proto.c`) reste la
référence : encodeurs OUT et décodeurs IN reproduits ici à l'identique (trames
fixes de 64 octets, zéro-paddées, en-tête `[version, type, payload_len]`).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Iterable, Optional, Tuple, Union

# --- Constantes ADR-0033 (contrat binaire, ne jamais diverger) --------------
VID = 0xCAFE
PID = 0x4012
USAGE_PAGE = 0xFF60
USAGE = 0x0061
REPORT_SIZE = 64
VERSION = 0x01
MAX_PAYLOAD = 61
MAX_PAIRS = 30
MAX_POSITION = 84


class MsgType(IntEnum):
    # Hôte PC -> Clavicore.
    VIRT_KEY_EVENTS = 0x01
    VIRT_RELEASE_ALL = 0x02
    GET_STATUS = 0x03
    SET_HOST_KBD = 0x04
    # Clavicore -> hôte PC.
    PHYS_KEY_EVENTS = 0x81
    STATUS = 0x82
    PROTOCOL_ERROR = 0x83


class ErrorReason(IntEnum):
    BAD_VERSION = 1
    UNKNOWN_TYPE = 2
    BAD_LENGTH = 3
    BAD_POSITION = 4
    REJECTED_IN_MODE = 5


OUT_TYPES = frozenset(
    {
        MsgType.VIRT_KEY_EVENTS,
        MsgType.VIRT_RELEASE_ALL,
        MsgType.GET_STATUS,
        MsgType.SET_HOST_KBD,
    }
)
IN_TYPES = frozenset(
    {MsgType.PHYS_KEY_EVENTS, MsgType.STATUS, MsgType.PROTOCOL_ERROR}
)


class ProtocolError(Exception):
    """Trame invalide : porte le motif ADR-0033 et le type rejeté."""

    def __init__(self, reason: ErrorReason, rejected_type: int = 0, detail: str = ""):
        self.reason = reason
        self.rejected_type = rejected_type
        self.detail = detail
        message = f"{reason.name} (type=0x{rejected_type:02X})"
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)


@dataclass(frozen=True)
class KeyEvent:
    position: int  # 1..84
    pressed: bool


@dataclass(frozen=True)
class StatusMessage:
    host_kbd: bool
    maintenance: bool
    local_solenoids: bool
    usb_midi_out: bool
    keymap_pos_count: int
    virt_held: int
    phys_held: int
    flags: int = 0


@dataclass(frozen=True)
class ProtocolErrorMessage:
    rejected_type: int
    reason: int


@dataclass(frozen=True)
class PhysKeyEventsMessage:
    events: Tuple[KeyEvent, ...]


@dataclass(frozen=True)
class DecodedOutMessage:
    msg_type: MsgType
    key_events: Tuple[KeyEvent, ...] = ()
    host_kbd_enabled: Optional[bool] = None


InMessage = Union[PhysKeyEventsMessage, StatusMessage, ProtocolErrorMessage]


# --- Helpers de validation ---------------------------------------------------

def _as_report(report: Union[bytes, bytearray, memoryview]) -> bytes:
    data = bytes(report)
    if len(data) != REPORT_SIZE:
        rejected = data[1] if len(data) >= 2 else 0
        raise ProtocolError(
            ErrorReason.BAD_LENGTH, rejected, f"attendu {REPORT_SIZE} octets"
        )
    return data


def _validate_header(data: bytes, allowed: frozenset) -> Tuple[MsgType, int]:
    if data[0] != VERSION:
        raise ProtocolError(ErrorReason.BAD_VERSION, data[1])
    try:
        msg_type = MsgType(data[1])
    except ValueError:
        raise ProtocolError(ErrorReason.UNKNOWN_TYPE, data[1]) from None
    if msg_type not in allowed:
        raise ProtocolError(ErrorReason.UNKNOWN_TYPE, data[1])
    payload_len = data[2]
    if payload_len > MAX_PAYLOAD:
        raise ProtocolError(ErrorReason.BAD_LENGTH, data[1])
    if payload_len + 3 > REPORT_SIZE:
        raise ProtocolError(ErrorReason.BAD_LENGTH, data[1])
    return msg_type, payload_len


def _decode_key_pairs(data: bytes, payload_len: int, msg_type: MsgType) -> Tuple[KeyEvent, ...]:
    if payload_len < 2 or payload_len > 2 * MAX_PAIRS or payload_len % 2 != 0:
        raise ProtocolError(ErrorReason.BAD_LENGTH, int(msg_type))
    count = payload_len // 2
    events = []
    for index in range(count):
        position = data[3 + index * 2]
        pressed = data[4 + index * 2]
        if position < 1 or position > MAX_POSITION:
            raise ProtocolError(ErrorReason.BAD_POSITION, int(msg_type))
        if pressed > 1:
            # Le firmware Clavicore classe un état > 1 en BAD_LENGTH.
            raise ProtocolError(ErrorReason.BAD_LENGTH, int(msg_type))
        events.append(KeyEvent(position=position, pressed=bool(pressed)))
    return tuple(events)


def _blank_report(msg_type: MsgType, payload_len: int) -> bytearray:
    report = bytearray(REPORT_SIZE)
    report[0] = VERSION
    report[1] = int(msg_type)
    report[2] = payload_len
    return report


# --- Encodeurs OUT (PC -> Clavicore) ----------------------------------------

def encode_virt_key_events(events: Iterable[KeyEvent]) -> bytes:
    items = list(events)
    if not 1 <= len(items) <= MAX_PAIRS:
        raise ValueError(f"1..{MAX_PAIRS} événements attendus, reçu {len(items)}")
    for event in items:
        if not 1 <= event.position <= MAX_POSITION:
            raise ValueError(f"position hors 1..{MAX_POSITION}: {event.position}")
    report = _blank_report(MsgType.VIRT_KEY_EVENTS, len(items) * 2)
    for index, event in enumerate(items):
        report[3 + index * 2] = event.position
        report[4 + index * 2] = 1 if event.pressed else 0
    return bytes(report)


def encode_virt_release_all() -> bytes:
    return bytes(_blank_report(MsgType.VIRT_RELEASE_ALL, 0))


def encode_get_status() -> bytes:
    return bytes(_blank_report(MsgType.GET_STATUS, 0))


def encode_set_host_kbd(enabled: bool) -> bytes:
    report = _blank_report(MsgType.SET_HOST_KBD, 1)
    report[3] = 1 if enabled else 0
    return bytes(report)


# --- Encodeurs IN (pour tests / faux Clavicore) -----------------------------

def encode_phys_key_events(events: Iterable[KeyEvent]) -> bytes:
    items = list(events)
    if not 1 <= len(items) <= MAX_PAIRS:
        raise ValueError(f"1..{MAX_PAIRS} événements attendus, reçu {len(items)}")
    for event in items:
        if not 1 <= event.position <= MAX_POSITION:
            raise ValueError(f"position hors 1..{MAX_POSITION}: {event.position}")
    report = _blank_report(MsgType.PHYS_KEY_EVENTS, len(items) * 2)
    for index, event in enumerate(items):
        report[3 + index * 2] = event.position
        report[4 + index * 2] = 1 if event.pressed else 0
    return bytes(report)


def encode_status(
    *,
    host_kbd: bool = False,
    maintenance: bool = False,
    local_solenoids: bool = False,
    usb_midi_out: bool = False,
    keymap_pos_count: int = MAX_POSITION,
    virt_held: int = 0,
    phys_held: int = 0,
) -> bytes:
    flags = 0
    if host_kbd:
        flags |= 0x01
    if maintenance:
        flags |= 0x02
    if local_solenoids:
        flags |= 0x04
    if usb_midi_out:
        flags |= 0x08
    report = _blank_report(MsgType.STATUS, 4)
    report[3] = flags & 0xFF
    report[4] = keymap_pos_count & 0xFF
    report[5] = virt_held & 0xFF
    report[6] = phys_held & 0xFF
    return bytes(report)


def encode_protocol_error(rejected_type: int, reason: int) -> bytes:
    report = _blank_report(MsgType.PROTOCOL_ERROR, 2)
    report[3] = rejected_type & 0xFF
    report[4] = reason & 0xFF
    return bytes(report)


# --- Décodeurs ---------------------------------------------------------------

def decode_out_report(report: Union[bytes, bytearray, memoryview]) -> DecodedOutMessage:
    data = _as_report(report)
    msg_type, payload_len = _validate_header(data, OUT_TYPES)

    if msg_type is MsgType.VIRT_KEY_EVENTS:
        return DecodedOutMessage(
            msg_type=msg_type, key_events=_decode_key_pairs(data, payload_len, msg_type)
        )
    if msg_type in (MsgType.VIRT_RELEASE_ALL, MsgType.GET_STATUS):
        if payload_len != 0:
            raise ProtocolError(ErrorReason.BAD_LENGTH, int(msg_type))
        return DecodedOutMessage(msg_type=msg_type)
    if msg_type is MsgType.SET_HOST_KBD:
        if payload_len != 1 or data[3] > 1:
            raise ProtocolError(ErrorReason.BAD_LENGTH, int(msg_type))
        return DecodedOutMessage(msg_type=msg_type, host_kbd_enabled=bool(data[3]))
    raise ProtocolError(ErrorReason.UNKNOWN_TYPE, int(msg_type))


def decode_in_report(report: Union[bytes, bytearray, memoryview]) -> InMessage:
    data = _as_report(report)
    msg_type, payload_len = _validate_header(data, IN_TYPES)

    if msg_type is MsgType.PHYS_KEY_EVENTS:
        return PhysKeyEventsMessage(
            events=_decode_key_pairs(data, payload_len, msg_type)
        )
    if msg_type is MsgType.STATUS:
        if payload_len != 4:
            raise ProtocolError(ErrorReason.BAD_LENGTH, int(msg_type))
        flags = data[3]
        return StatusMessage(
            host_kbd=bool(flags & 0x01),
            maintenance=bool(flags & 0x02),
            local_solenoids=bool(flags & 0x04),
            usb_midi_out=bool(flags & 0x08),
            keymap_pos_count=data[4],
            virt_held=data[5],
            phys_held=data[6],
            flags=flags,
        )
    if msg_type is MsgType.PROTOCOL_ERROR:
        if payload_len != 2:
            raise ProtocolError(ErrorReason.BAD_LENGTH, int(msg_type))
        return ProtocolErrorMessage(rejected_type=data[3], reason=data[4])
    raise ProtocolError(ErrorReason.UNKNOWN_TYPE, int(msg_type))
