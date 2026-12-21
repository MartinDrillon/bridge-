from __future__ import annotations

from pathlib import Path

import pytest

from clavicore_bridge import hid_transport
from clavicore_bridge.hid_transport import (
    ClavicoreHidTransport,
    TransportError,
    _descriptor_has_usage,
    find_linux_hidraw_node,
)

RAW_HID_DESCRIPTOR = bytes.fromhex(
    "0660ff0961a101150026ff007508954009628102096395409102c0"
)
OTHER_DESCRIPTOR = bytes.fromhex(
    "0660ff0962a101150026ff007508954009628102096395409102c0"
)


def _add_hidraw(
    sysfs: Path,
    dev: Path,
    name: str,
    *,
    vid: int,
    pid: int,
    descriptor: bytes,
) -> Path:
    device = sysfs / "class" / "hidraw" / name / "device"
    device.mkdir(parents=True, exist_ok=True)
    (device / "uevent").write_text(
        f"HID_ID=0003:{vid:08X}:{pid:08X}\nHID_NAME=Clavicore\n",
        encoding="utf-8",
    )
    (device / "report_descriptor").write_bytes(descriptor)
    node = dev / name
    node.write_bytes(b"")
    return node


class FakeHidDevice:
    def __init__(self) -> None:
        self.opened_path: bytes | None = None
        self.closed = False
        self.written: list[bytes] = []

    def open_path(self, path: bytes) -> None:
        if not isinstance(path, bytes):
            raise TypeError("path doit être bytes")
        self.opened_path = path

    def set_nonblocking(self, _mode: int) -> None:
        return None

    def write(self, data: bytes) -> int:
        self.written.append(bytes(data))
        return len(data)

    def read(self, _size: int, _timeout_ms: int) -> bytes:
        return b""

    def close(self) -> None:
        self.closed = True


class FakeHidModule:
    def __init__(self, devices: list[dict], device: FakeHidDevice | None = None):
        self.devices = devices
        self.created: list[FakeHidDevice] = []
        self.provided_device = device

    def enumerate(self, _vid: int, _pid: int) -> list[dict]:
        return list(self.devices)

    def device(self) -> FakeHidDevice:
        if self.provided_device is not None:
            return self.provided_device
        device = FakeHidDevice()
        self.created.append(device)
        return device


def test_descriptor_matcher_detects_usage_pair():
    assert _descriptor_has_usage(RAW_HID_DESCRIPTOR, 0xFF60, 0x0061)
    assert not _descriptor_has_usage(RAW_HID_DESCRIPTOR, 0xFF60, 0x0062)
    assert not _descriptor_has_usage(RAW_HID_DESCRIPTOR, 0xFF00, 0x0061)
    assert _descriptor_has_usage(OTHER_DESCRIPTOR, 0xFF60, 0x0062)


def test_exact_match_has_priority_over_linux_fallback(tmp_path: Path, monkeypatch):
    sysfs = tmp_path / "sys"
    dev = tmp_path / "dev"
    dev.mkdir()
    _add_hidraw(sysfs, dev, "hidraw0", vid=0xCAFE, pid=0x4012,
                descriptor=RAW_HID_DESCRIPTOR)
    devices = [
        {"path": "1-5:1.4", "vendor_id": 0xCAFE, "product_id": 0x4012,
         "usage_page": 0, "usage": 0, "interface_number": 4},
        {"path": "1-5:1.2", "vendor_id": 0xCAFE, "product_id": 0x4012,
         "usage_page": 0xFF60, "usage": 0x0061, "interface_number": 2},
    ]
    monkeypatch.setattr(hid_transport, "hid", FakeHidModule(devices))
    transport = ClavicoreHidTransport(sysfs_root=sysfs, dev_root=dev)
    assert transport.find_path() == "1-5:1.2"


def test_linux_enumerate_with_zero_usage_falls_back_to_hidraw_descriptor(
    tmp_path: Path, monkeypatch
):
    sysfs = tmp_path / "sys"
    dev = tmp_path / "dev"
    dev.mkdir()
    _add_hidraw(sysfs, dev, "hidraw0", vid=0xCAFE, pid=0x4012,
                descriptor=OTHER_DESCRIPTOR)
    expected = _add_hidraw(sysfs, dev, "hidraw1", vid=0xCAFE, pid=0x4012,
                           descriptor=RAW_HID_DESCRIPTOR)
    _add_hidraw(sysfs, dev, "hidraw2", vid=0x1234, pid=0x5678,
                descriptor=RAW_HID_DESCRIPTOR)
    devices = [
        {"path": "1-5:1.4", "vendor_id": 0xCAFE, "product_id": 0x4012,
         "usage_page": 0, "usage": 0, "interface_number": 4},
    ]
    fake = FakeHidModule(devices)
    monkeypatch.setattr(hid_transport, "hid", fake)
    monkeypatch.setattr(hid_transport, "_is_linux", lambda: True)
    transport = ClavicoreHidTransport(sysfs_root=sysfs, dev_root=dev)

    assert transport.find_path() == str(expected)
    transport.open()
    assert transport.connected is True
    assert isinstance(transport._device, hid_transport._HidrawDevice)
    assert transport._device._path == str(expected)
    transport.close(release_on_close=False)


def test_linux_multiple_interfaces_with_none_usage_select_descriptor(
    tmp_path: Path, monkeypatch
):
    sysfs = tmp_path / "sys"
    dev = tmp_path / "dev"
    dev.mkdir()
    _add_hidraw(sysfs, dev, "hidraw0", vid=0xCAFE, pid=0x4012,
                descriptor=OTHER_DESCRIPTOR)
    expected = _add_hidraw(sysfs, dev, "hidraw1", vid=0xCAFE, pid=0x4012,
                           descriptor=RAW_HID_DESCRIPTOR)
    devices = [
        {"path": "1-5:1.3", "vendor_id": 0xCAFE, "product_id": 0x4012,
         "usage_page": None, "usage": None, "interface_number": 3},
        {"path": "1-5:1.4", "vendor_id": 0xCAFE, "product_id": 0x4012,
         "usage_page": None, "usage": None, "interface_number": 4},
    ]
    monkeypatch.setattr(hid_transport, "hid", FakeHidModule(devices))
    monkeypatch.setattr(hid_transport, "_is_linux", lambda: True)
    transport = ClavicoreHidTransport(sysfs_root=sysfs, dev_root=dev)
    assert transport.find_path() == str(expected)
    assert find_linux_hidraw_node(
        0xCAFE, 0x4012, 0xFF60, 0x0061, sysfs_root=sysfs, dev_root=dev
    ) == str(expected)


def test_linux_fallback_single_device_without_sysfs_node_uses_enumerate_path(
    tmp_path: Path, monkeypatch
):
    sysfs = tmp_path / "sys"
    dev = tmp_path / "dev"
    dev.mkdir()
    (sysfs / "class" / "hidraw").mkdir(parents=True)
    devices = [
        {"path": "1-5:1.4", "vendor_id": 0xCAFE, "product_id": 0x4012,
         "usage_page": 0, "usage": 0, "interface_number": 4},
    ]
    monkeypatch.setattr(hid_transport, "hid", FakeHidModule(devices))
    monkeypatch.setattr(hid_transport, "_is_linux", lambda: True)
    transport = ClavicoreHidTransport(sysfs_root=sysfs, dev_root=dev)
    assert transport.find_path() == "1-5:1.4"


def test_exact_hidapi_open_encodes_str_path_as_bytes(monkeypatch):
    device = FakeHidDevice()
    devices = [
        {"path": "1-5:1.2", "vendor_id": 0xCAFE, "product_id": 0x4012,
         "usage_page": 0xFF60, "usage": 0x0061},
    ]
    monkeypatch.setattr(hid_transport, "hid", FakeHidModule(devices, device))
    monkeypatch.setattr(hid_transport, "_is_linux", lambda: False)
    transport = ClavicoreHidTransport()
    transport.open()
    assert device.opened_path == b"1-5:1.2"
    transport.send_report(bytes(64))
    assert device.written == [b"\x00" + bytes(64)]
    transport.close(release_on_close=False)
    assert device.closed is True


def test_open_permission_denied_raises_clear_transport_error(
    tmp_path: Path, monkeypatch
):
    sysfs = tmp_path / "sys"
    dev = tmp_path / "dev"
    dev.mkdir()
    _add_hidraw(sysfs, dev, "hidraw0", vid=0xCAFE, pid=0x4012,
                descriptor=RAW_HID_DESCRIPTOR)
    devices = [
        {"path": "1-5:1.4", "vendor_id": 0xCAFE, "product_id": 0x4012,
         "usage_page": 0, "usage": 0, "interface_number": 4},
    ]
    monkeypatch.setattr(hid_transport, "hid", FakeHidModule(devices))
    monkeypatch.setattr(hid_transport, "_is_linux", lambda: True)

    def denied(_path: str) -> int:
        raise PermissionError(13, "Permission denied", _path)

    monkeypatch.setattr(hid_transport, "_open_hidraw_fd", denied)
    transport = ClavicoreHidTransport(sysfs_root=sysfs, dev_root=dev)
    with pytest.raises(TransportError) as excinfo:
        transport.open()
    message = str(excinfo.value)
    assert "ouverture Raw HID impossible" in message
    assert "Permission denied" in message
    assert "hidraw0" in message


def test_module_hidapi_absent_raises_explicit_error(monkeypatch):
    monkeypatch.setattr(hid_transport, "hid", None)
    transport = ClavicoreHidTransport()
    with pytest.raises(TransportError, match="module hidapi indisponible"):
        transport.open()
    with pytest.raises(TransportError, match="module hidapi indisponible"):
        transport.find_path()
