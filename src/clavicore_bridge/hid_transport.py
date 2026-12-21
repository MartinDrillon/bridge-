"""Transport USB Raw HID (ADR-0033) via `hidapi`.

Le transport ne connaît que des trames de 64 octets ; l'encodage/décodage est
dans `protocol.py`.

Sous Linux, `hidapi` peut être compilé avec le backend **libusb** : il ne
renseigne alors ni `usage_page` ni `usage` dans `enumerate()` et ouvre
`/dev/bus/usb/*/*` (souvent inaccessible sans règle udev). Le transport garde
la correspondance exacte `(VID, PID, usage_page, usage)` prioritaire puis, sur
Linux uniquement, se replie sur le nœud `/dev/hidraw*` correspondant au
descripteur HID (usage page/usage, sinon unique interface VID/PID).
"""

from __future__ import annotations

import os
import select
import sys
from abc import ABC, abstractmethod
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .protocol import (
    PID,
    REPORT_SIZE,
    USAGE,
    USAGE_PAGE,
    VID,
    encode_virt_release_all,
)

try:  # `hidapi` est optionnel hors Windows / hors tests unitaires.
    import hid  # type: ignore
except Exception:  # noqa: BLE001  # pragma: no cover - dépend de la machine
    hid = None  # type: ignore


class TransportError(Exception):
    """Échec d'ouverture, d'écriture ou de lecture Raw HID."""


class BridgeTransport(ABC):
    """Interface minimale consommée par `bench`, `runtime`, `status`, `monitor`."""

    @abstractmethod
    def open(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def send_report(self, report: bytes) -> None: ...

    @abstractmethod
    def read_report(self, timeout_ms: int = 100) -> bytes | None: ...

    @property
    @abstractmethod
    def connected(self) -> bool: ...


def _normalize_input(data: Sequence[int]) -> bytes | None:
    """Windows peut renvoyer 65 octets (Report ID 0 en tête) : normalise à 64."""
    octets = bytes(data)
    if not octets:
        return None
    if len(octets) == REPORT_SIZE + 1 and octets[0] == 0x00:
        octets = octets[1:]
    if len(octets) < REPORT_SIZE:
        octets = octets + bytes(REPORT_SIZE - len(octets))
    elif len(octets) > REPORT_SIZE:
        octets = octets[:REPORT_SIZE]
    return octets


def _is_linux() -> bool:
    return sys.platform.startswith("linux")


def _open_hidraw_fd(path: str) -> int:
    return os.open(path, os.O_RDWR | os.O_NONBLOCK)


class _HidrawDevice:
    """Périphérique `/dev/hidraw*` ouvert directement (repli Linux).

    Le descripteur Clavicore (ADR-0033) n'utilise pas de Report ID : les trames
    font exactement 64 octets, sans octet de préfixe.
    """

    def __init__(self, path: str) -> None:
        self._path = path
        self._fd: int | None = _open_hidraw_fd(path)

    def set_nonblocking(self, mode: int) -> None:
        # Déjà ouvert avec O_NONBLOCK ; les délais sont gérés par select().
        return None

    def write(self, data: bytes) -> int:
        fd = self._fd
        if fd is None:
            raise OSError("périphérique hidraw fermé")
        view = memoryview(data)
        total = 0
        while total < len(view):
            try:
                written = os.write(fd, view[total:])
            except BlockingIOError:
                _, writable, _ = select.select([], [fd], [], 0.5)
                if not writable:
                    raise OSError("écriture hidraw: délai dépassé") from None
                continue
            except InterruptedError:
                continue
            if written <= 0:
                raise OSError("écriture hidraw refusée")
            total += written
        return total

    def read(self, size: int, timeout_ms: int) -> bytes:
        fd = self._fd
        if fd is None:
            raise OSError("périphérique hidraw fermé")
        try:
            readable, _, _ = select.select([fd], [], [], max(timeout_ms, 0) / 1000.0)
        except InterruptedError:
            return b""
        if not readable:
            return b""
        try:
            return os.read(fd, size)
        except (BlockingIOError, InterruptedError):
            return b""

    def close(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is not None:
            os.close(fd)


def _descriptor_has_usage(
    descriptor: bytes, usage_page: int, usage: int
) -> bool:
    """Vérifie l'usage de la collection racine (Usage Page, Usage) HID."""
    index = 0
    current_page: int | None = None
    last_usage: tuple[int, int] | None = None
    length = len(descriptor)
    while index < length:
        prefix = descriptor[index]
        index += 1
        if prefix == 0xFE:  # long item: data size + data
            if index + 2 > length:
                return False
            long_size = descriptor[index]
            index += 2 + long_size
            continue
        item_size = 4 if (prefix & 0x03) == 3 else (prefix & 0x03)
        if index + item_size > length:
            return False
        value = int.from_bytes(descriptor[index:index + item_size], "little")
        index += item_size
        item_type = (prefix >> 2) & 0x03
        tag = (prefix >> 4) & 0x0F
        if item_type == 1 and tag == 0:  # Global: Usage Page
            current_page = value
            continue
        if item_type == 2 and tag == 0:  # Local: Usage
            page: int | None
            if item_size == 4:
                page = (value >> 16) & 0xFFFF
                item_usage = value & 0xFFFF
            else:
                page = current_page
                item_usage = value
            if page is not None:
                last_usage = (page, item_usage)
            continue
        if item_type == 0 and tag == 0x0A:  # Main: Collection
            if last_usage == (usage_page, usage):
                return True
            last_usage = None
    return False


def _parse_uevent_identity(text: str) -> tuple[int, int] | None:
    for line in text.splitlines():
        if not line.startswith("HID_ID="):
            continue
        parts = line.split("=", 1)[1].strip().split(":")
        if len(parts) != 3:
            return None
        try:
            return int(parts[1], 16), int(parts[2], 16)
        except ValueError:
            return None
    return None


def find_linux_hidraw_node(
    vid: int,
    pid: int,
    usage_page: int,
    usage: int,
    *,
    sysfs_root: Path | None = None,
    dev_root: Path | None = None,
) -> str | None:
    """Nœud `/dev/hidraw*` du Clavicore (VID/PID + descripteur HID).

    Priorité au périphérique dont le descripteur contient la paire
    `(usage_page, usage)` ; à défaut, accepte l'unique nœud de ce VID/PID.
    """
    sysfs = Path("/sys") if sysfs_root is None else Path(sysfs_root)
    dev = Path("/dev") if dev_root is None else Path(dev_root)
    class_root = sysfs / "class" / "hidraw"
    try:
        entries = sorted(class_root.glob("hidraw*"))
    except OSError:
        return None
    same_ids: list[tuple[Path, bool]] = []
    for entry in entries:
        node = dev / entry.name
        try:
            if not node.exists():
                continue
        except OSError:
            continue
        device_dir = entry / "device"
        try:
            uevent = (device_dir / "uevent").read_text(encoding="utf-8")
        except OSError:
            continue
        identity = _parse_uevent_identity(uevent)
        if identity != (vid, pid):
            continue
        try:
            descriptor = (device_dir / "report_descriptor").read_bytes()
        except OSError:
            descriptor = b""
        matches_descriptor = bool(descriptor) and _descriptor_has_usage(
            descriptor, usage_page, usage
        )
        same_ids.append((node, matches_descriptor))
    for node, matches in same_ids:
        if matches:
            return str(node)
    if len(same_ids) == 1:
        return str(same_ids[0][0])
    return None


class ClavicoreHidTransport(BridgeTransport):
    """Auto-détection `(0xCAFE, 0x4012, 0xFF60, 0x0061)` + reconnexion propre."""

    def __init__(
        self,
        vid: int = VID,
        pid: int = PID,
        usage_page: int = USAGE_PAGE,
        usage: int = USAGE,
        *,
        auto_reconnect: bool = True,
        sysfs_root: Path | None = None,
        dev_root: Path | None = None,
    ):
        self.vid = vid
        self.pid = pid
        self.usage_page = usage_page
        self.usage = usage
        self.auto_reconnect = auto_reconnect
        self._sysfs_root = Path("/sys") if sysfs_root is None else Path(sysfs_root)
        self._dev_root = Path("/dev") if dev_root is None else Path(dev_root)
        self._device: Any = None
        self._path: bytes | str | None = None

    # --- Détection / cycle de vie ---------------------------------------
    @staticmethod
    def _matches(device: dict, vid: int, pid: int, usage_page: int, usage: int) -> bool:
        return (
            device.get("vendor_id") == vid
            and device.get("product_id") == pid
            and device.get("usage_page") == usage_page
            and device.get("usage") == usage
        )

    def _enumerate(self) -> list[dict]:
        if hid is None:
            raise TransportError("module hidapi indisponible")
        try:
            return list(hid.enumerate(self.vid, self.pid))
        except Exception as exc:  # pragma: no cover - spécifique OS
            raise TransportError(f"énumération hidapi impossible: {exc}") from exc

    def _linux_hidraw_node(self) -> str | None:
        if not _is_linux():
            return None
        return find_linux_hidraw_node(
            self.vid,
            self.pid,
            self.usage_page,
            self.usage,
            sysfs_root=self._sysfs_root,
            dev_root=self._dev_root,
        )

    def _is_hidraw_node_path(self, path: bytes | str) -> bool:
        try:
            text = os.fsdecode(path)
        except TypeError:
            return False
        return Path(text).name.startswith("hidraw")

    def find_path(self) -> bytes | str | None:
        devices = self._enumerate()
        for device in devices:
            if self._matches(device, self.vid, self.pid, self.usage_page, self.usage):
                return device.get("path")
        if _is_linux():
            node = self._linux_hidraw_node()
            if node is not None:
                return node
            # hidapi Linux (libusb) peut renvoyer usage_page/usage à 0/None :
            # unique interface VID/PID sans usage contradictoire.
            candidates = [
                device
                for device in devices
                if device.get("vendor_id") == self.vid
                and device.get("product_id") == self.pid
                and device.get("usage_page") in (0, None)
                and device.get("usage") in (0, None)
            ]
            if len(candidates) == 1:
                return candidates[0].get("path")
        return None

    @property
    def connected(self) -> bool:
        return self._device is not None

    def _open_hidraw_node(self, node: str) -> Any:
        try:
            return _HidrawDevice(node)
        except OSError as exc:
            raise TransportError(
                f"ouverture Raw HID impossible ({node}): {exc}"
            ) from exc

    def _open_hidapi_device(self, path: bytes | str) -> Any:
        if hid is None:
            raise TransportError("module hidapi indisponible")
        device = hid.device()
        open_path = os.fsencode(path) if isinstance(path, str) else path
        try:
            device.open_path(open_path)
            try:
                device.set_nonblocking(0)
            except Exception:  # noqa: BLE001, S110  # pragma: no cover - hidapi
                pass
        except Exception as exc:
            raise TransportError(f"ouverture Raw HID impossible: {exc}") from exc
        return device

    def open(self) -> None:
        if self._device is not None:
            return
        if hid is None:
            raise TransportError("module hidapi indisponible")
        path = self.find_path()
        if path is None:
            raise TransportError(
                f"Clavicore Raw HID introuvable "
                f"(VID={self.vid:#06x}, PID={self.pid:#06x}, "
                f"usage_page={self.usage_page:#06x}, usage={self.usage:#06x})"
            )
        if _is_linux() and self._is_hidraw_node_path(path):
            device = self._open_hidraw_node(os.fsdecode(path))
        else:
            try:
                device = self._open_hidapi_device(path)
            except TransportError as exc:
                if not _is_linux():
                    raise
                node = self._linux_hidraw_node()
                if node is None:
                    raise
                try:
                    device = self._open_hidraw_node(node)
                except TransportError as node_exc:
                    raise TransportError(
                        f"{exc}; repli hidraw: {node_exc}"
                    ) from node_exc
        self._device = device
        self._path = path

    def _reopen(self) -> bool:
        if not self.auto_reconnect:
            return False
        try:
            self._device = None
            self.open()
            return True
        except TransportError:
            return False

    def close(self, *, release_on_close: bool = True) -> None:
        device = self._device
        if device is None:
            return
        if release_on_close:
            try:
                self.send_report(encode_virt_release_all())
            except Exception:  # noqa: BLE001, S110
                pass
        try:
            device.close()
        finally:
            self._device = None
            self._path = None

    # --- Écriture / lecture ---------------------------------------------
    def _write_payload(self, payload: bytes) -> Any:
        device = self._device
        if isinstance(device, _HidrawDevice):
            # hidraw sans Report ID : trame brute de 64 octets.
            return device.write(payload)
        # Windows hidapi : préfixer le Report ID 0 (65 octets écrits).
        return device.write(b"\x00" + payload)

    def send_report(self, report: bytes) -> None:
        payload = bytes(report)
        if len(payload) != REPORT_SIZE:
            raise TransportError(
                f"trame de {len(payload)} octets (attendu {REPORT_SIZE})"
            )
        if self._device is None and not self._reopen():
            raise TransportError("transport Raw HID non connecté")
        try:
            written = self._write_payload(payload)
        except Exception as exc:
            self._device = None
            if self._reopen():
                try:
                    written = self._write_payload(payload)
                except Exception as second_exc:
                    self._device = None
                    raise TransportError(
                        f"écriture Raw HID impossible: {second_exc}"
                    ) from second_exc
            else:
                raise TransportError(f"écriture Raw HID impossible: {exc}") from exc
        if written is not None and written < 0:
            raise TransportError(f"écriture Raw HID refusée ({written})")

    def read_report(self, timeout_ms: int = 100) -> bytes | None:
        if self._device is None and not self._reopen():
            return None
        try:
            data = self._device.read(REPORT_SIZE, timeout_ms)
        except Exception as exc:
            self._device = None
            raise TransportError(f"lecture Raw HID impossible: {exc}") from exc
        if not data:
            return None
        return _normalize_input(data)


def open_transport() -> ClavicoreHidTransport:
    transport = ClavicoreHidTransport()
    transport.open()
    return transport
