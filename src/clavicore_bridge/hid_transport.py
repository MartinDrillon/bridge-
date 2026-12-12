"""Transport USB Raw HID (ADR-0033) via `hidapi`.

Le transport ne connaît que des trames de 64 octets ; l'encodage/décodage est
dans `protocol.py`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, List, Optional, Sequence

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
except Exception:  # pragma: no cover - dépend de la machine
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
    def read_report(self, timeout_ms: int = 100) -> Optional[bytes]: ...

    @property
    @abstractmethod
    def connected(self) -> bool: ...


def _normalize_input(data: Sequence[int]) -> Optional[bytes]:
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
    ):
        self.vid = vid
        self.pid = pid
        self.usage_page = usage_page
        self.usage = usage
        self.auto_reconnect = auto_reconnect
        self._device: Any = None
        self._path: Optional[bytes] = None

    # --- Détection / cycle de vie ---------------------------------------
    @staticmethod
    def _matches(device: dict, vid: int, pid: int, usage_page: int, usage: int) -> bool:
        return (
            device.get("vendor_id") == vid
            and device.get("product_id") == pid
            and device.get("usage_page") == usage_page
            and device.get("usage") == usage
        )

    def _enumerate(self) -> List[dict]:
        if hid is None:
            raise TransportError("module hidapi indisponible")
        try:
            return list(hid.enumerate(self.vid, self.pid))
        except Exception as exc:  # pragma: no cover - spécifique OS
            raise TransportError(f"énumération hidapi impossible: {exc}") from exc

    def find_path(self) -> Optional[bytes]:
        for device in self._enumerate():
            if self._matches(device, self.vid, self.pid, self.usage_page, self.usage):
                return device.get("path")
        return None

    @property
    def connected(self) -> bool:
        return self._device is not None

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
        device = hid.device()
        try:
            device.open_path(path)
            try:
                device.set_nonblocking(0)
            except Exception:  # pragma: no cover - certaines versions hidapi
                pass
        except Exception as exc:
            raise TransportError(f"ouverture Raw HID impossible: {exc}") from exc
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
            except Exception:
                pass
        try:
            device.close()
        finally:
            self._device = None
            self._path = None

    # --- Écriture / lecture ---------------------------------------------
    def send_report(self, report: bytes) -> None:
        payload = bytes(report)
        if len(payload) != REPORT_SIZE:
            raise TransportError(
                f"trame de {len(payload)} octets (attendu {REPORT_SIZE})"
            )
        if self._device is None and not self._reopen():
            raise TransportError("transport Raw HID non connecté")
        # Windows hidapi : préfixer le Report ID 0 (65 octets écrits).
        try:
            written = self._device.write(b"\x00" + payload)
        except Exception as exc:
            self._device = None
            if self._reopen():
                try:
                    written = self._device.write(b"\x00" + payload)
                except Exception as second_exc:
                    self._device = None
                    raise TransportError(
                        f"écriture Raw HID impossible: {second_exc}"
                    ) from second_exc
            else:
                raise TransportError(f"écriture Raw HID impossible: {exc}") from exc
        if written is not None and written < 0:
            raise TransportError(f"écriture Raw HID refusée ({written})")

    def read_report(self, timeout_ms: int = 100) -> Optional[bytes]:
        if self._device is None:
            if not self._reopen():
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
