from __future__ import annotations

import pytest

from clavicore_bridge.protocol import (
    ErrorReason,
    KeyEvent,
    MsgType,
    PhysKeyEventsMessage,
    ProtocolError,
    ProtocolErrorMessage,
    StatusMessage,
    decode_in_report,
    decode_out_report,
    encode_get_status,
    encode_phys_key_events,
    encode_protocol_error,
    encode_set_host_kbd,
    encode_status,
    encode_virt_key_events,
    encode_virt_release_all,
    REPORT_SIZE,
    VERSION,
)


def test_virt_key_events_roundtrip():
    events = [KeyEvent(1, True), KeyEvent(84, False), KeyEvent(40, True)]
    report = encode_virt_key_events(events)
    assert len(report) == REPORT_SIZE
    assert report[0] == VERSION
    assert report[1] == MsgType.VIRT_KEY_EVENTS
    assert report[2] == 6
    decoded = decode_out_report(report)
    assert decoded.msg_type is MsgType.VIRT_KEY_EVENTS
    assert decoded.key_events == tuple(events)
    assert report[9:] == bytes(REPORT_SIZE - 9)


def test_virt_key_events_batches_1_to_30():
    for count in (1, 2, 29, 30):
        events = [KeyEvent((i % 84) + 1, i % 2 == 0) for i in range(count)]
        report = encode_virt_key_events(events)
        assert report[2] == count * 2
        assert decode_out_report(report).key_events == tuple(events)


def test_virt_key_events_reject_counts():
    with pytest.raises(ValueError):
        encode_virt_key_events([])
    with pytest.raises(ValueError):
        encode_virt_key_events([KeyEvent(1, True)] * 31)
    with pytest.raises(ValueError):
        encode_virt_key_events([KeyEvent(0, True)])
    with pytest.raises(ValueError):
        encode_virt_key_events([KeyEvent(85, True)])


def test_release_get_status_set_host_kbd():
    assert decode_out_report(encode_virt_release_all()).msg_type is MsgType.VIRT_RELEASE_ALL
    assert decode_out_report(encode_get_status()).msg_type is MsgType.GET_STATUS
    decoded = decode_out_report(encode_set_host_kbd(True))
    assert decoded.msg_type is MsgType.SET_HOST_KBD
    assert decoded.host_kbd_enabled is True
    assert decode_out_report(encode_set_host_kbd(False)).host_kbd_enabled is False


def test_in_phys_key_events():
    events = [KeyEvent(25, True), KeyEvent(25, False)]
    message = decode_in_report(encode_phys_key_events(events))
    assert isinstance(message, PhysKeyEventsMessage)
    assert message.events == tuple(events)


def test_in_status_flags():
    report = encode_status(
        host_kbd=True,
        maintenance=True,
        local_solenoids=True,
        usb_midi_out=True,
        keymap_pos_count=84,
        virt_held=3,
        phys_held=2,
    )
    message = decode_in_report(report)
    assert isinstance(message, StatusMessage)
    assert message.flags == 0x0F
    assert message.host_kbd and message.maintenance
    assert message.local_solenoids and message.usb_midi_out
    assert message.keymap_pos_count == 84
    assert message.virt_held == 3
    assert message.phys_held == 2


def test_in_protocol_error_reasons():
    for reason in range(1, 6):
        message = decode_in_report(encode_protocol_error(0x01, reason))
        assert isinstance(message, ProtocolErrorMessage)
        assert message.rejected_type == 0x01
        assert message.reason == reason


def _frame(version=0x01, msg_type=0x01, payload_len=0, payload=b""):
    report = bytearray(REPORT_SIZE)
    report[0] = version
    report[1] = msg_type
    report[2] = payload_len
    report[3:3 + len(payload)] = payload
    return bytes(report)


def test_decode_rejects_bad_version():
    with pytest.raises(ProtocolError) as info:
        decode_out_report(_frame(version=0x02, msg_type=0x02))
    assert info.value.reason is ErrorReason.BAD_VERSION
    with pytest.raises(ProtocolError) as info:
        decode_in_report(_frame(version=0x03, msg_type=0x82, payload_len=4))
    assert info.value.reason is ErrorReason.BAD_VERSION


def test_decode_rejects_unknown_type():
    with pytest.raises(ProtocolError) as info:
        decode_out_report(_frame(msg_type=0x05))
    assert info.value.reason is ErrorReason.UNKNOWN_TYPE
    with pytest.raises(ProtocolError) as info:
        decode_in_report(_frame(msg_type=0x01))
    assert info.value.reason is ErrorReason.UNKNOWN_TYPE


def test_decode_rejects_bad_length():
    with pytest.raises(ProtocolError) as info:
        decode_out_report(b"\x01" * 63)
    assert info.value.reason is ErrorReason.BAD_LENGTH
    with pytest.raises(ProtocolError) as info:
        decode_out_report(_frame(msg_type=0x01, payload_len=0))
    assert info.value.reason is ErrorReason.BAD_LENGTH
    with pytest.raises(ProtocolError) as info:
        decode_out_report(_frame(msg_type=0x01, payload_len=3, payload=b"\x01\x01\x01"))
    assert info.value.reason is ErrorReason.BAD_LENGTH
    with pytest.raises(ProtocolError) as info:
        decode_out_report(_frame(msg_type=0x03, payload_len=1, payload=b"\x00"))
    assert info.value.reason is ErrorReason.BAD_LENGTH
    with pytest.raises(ProtocolError) as info:
        decode_out_report(_frame(msg_type=0x04, payload_len=1, payload=b"\x02"))
    assert info.value.reason is ErrorReason.BAD_LENGTH


def test_decode_rejects_bad_position_and_state():
    with pytest.raises(ProtocolError) as info:
        decode_out_report(_frame(msg_type=0x01, payload_len=2, payload=b"\x00\x01"))
    assert info.value.reason is ErrorReason.BAD_POSITION
    with pytest.raises(ProtocolError) as info:
        decode_out_report(_frame(msg_type=0x01, payload_len=2, payload=b"\x55\x01"))
    assert info.value.reason is ErrorReason.BAD_POSITION
    # Le firmware classe un état > 1 en BAD_LENGTH.
    with pytest.raises(ProtocolError) as info:
        decode_out_report(_frame(msg_type=0x01, payload_len=2, payload=b"\x01\x02"))
    assert info.value.reason is ErrorReason.BAD_LENGTH


def test_error_reason_values():
    assert int(ErrorReason.BAD_VERSION) == 1
    assert int(ErrorReason.UNKNOWN_TYPE) == 2
    assert int(ErrorReason.BAD_LENGTH) == 3
    assert int(ErrorReason.BAD_POSITION) == 4
    assert int(ErrorReason.REJECTED_IN_MODE) == 5
