"""Capture clavier Linux (evdev) : écoute passive + grab pendant le mode musique.

Le filtre pur `LinuxKeyboardFilterState` reproduit la sémantique de
`KeyboardFilterState` (Windows) avec les codes clavier Linux :
- F24 (appui unique) entre en mode musique et grab (EVIOCGRAB) le périphérique
  qui a émis, afin de supprimer les 45 codes HID de `music_layer` ;
- F23 (appui unique) sort du mode musique, puis le grab est relâché à la
  relâche de F23 (ou après un court délai de sécurité) ;
- les 45 codes HID de `music_layer` (A..Z, 1..9, F13..F22) sont traduits vers
  les positions iteMX2 via `geometry.yaml`, comme sous Windows ;
- la soupape Ctrl/Alt/Win laisse repasser les touches au système ;
- le tap court de ç (BACKSLASH, HID 0x31, Linux KEY_BACKSLASH=43) n'est jamais
  consommé ni mappé, et n'active jamais le mode musique.

Le hook `EvdevKeyboardHook` écoute en lecture seule tous les claviers
`/dev/input/event*` sans les bloquer hors mode musique. Le module `evdev` est
optionnel : s'il est absent ou si `/dev/input` est illisible, le bridge affiche
un message clair et continue sans capture.
"""

from __future__ import annotations

import errno
import glob
import os
import select
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

from .geometry import GeometryTable
from .win_keyboard_hook import (
    FilterResult,
    KeyboardEvent,
    ModeChangeEvent,
)

_evdev: Any = None
try:  # dépendance Linux optionnelle (comme hidapi sur Windows)
    import evdev  # type: ignore[import-untyped]

    _evdev = evdev
except ImportError:  # pragma: no cover - dépend du poste
    pass

EV_KEY_TYPE = 1

# Codes clavier Linux (linux/input-event-codes.h) pour les noms HID de
# geometry.yaml / music_layer. KEY_F13..F22 diffèrent des scan codes Windows.
HID_TO_LINUX_KEYCODE = {
    "A": 30,
    "B": 48,
    "C": 46,
    "D": 32,
    "E": 18,
    "F": 33,
    "G": 34,
    "H": 35,
    "I": 23,
    "J": 36,
    "K": 37,
    "L": 38,
    "M": 50,
    "N": 49,
    "O": 24,
    "P": 25,
    "Q": 16,
    "R": 19,
    "S": 31,
    "T": 20,
    "U": 22,
    "V": 47,
    "W": 17,
    "X": 45,
    "Y": 21,
    "Z": 44,
    "N1": 2,
    "N2": 3,
    "N3": 4,
    "N4": 5,
    "N5": 6,
    "N6": 7,
    "N7": 8,
    "N8": 9,
    "N9": 10,
    "F13": 183,
    "F14": 184,
    "F15": 185,
    "F16": 186,
    "F17": 187,
    "F18": 188,
    "F19": 189,
    "F20": 190,
    "F21": 191,
    "F22": 192,
    "F23": 193,
    "F24": 194,
    "BACKSLASH": 43,
}

# HID BACKSLASH (0x31) -> clavier Linux KEY_BACKSLASH (43), équivalent du scan
# PS/2 0x2B sous Windows. Toujours en pass-through.
LINUX_KEY_BACKSLASH = 43

# Ctrl / Alt / Win (Metas) : déclenchent la soupape de sécurité.
LINUX_MODIFIER_KEYCODES = frozenset(
    {
        29,  # KEY_LEFTCTRL
        97,  # KEY_RIGHTCTRL
        56,  # KEY_LEFTALT
        100,  # KEY_RIGHTALT
        125,  # KEY_LEFTMETA
        126,  # KEY_RIGHTMETA
    }
)

KEYBOARD_KEYCODES = frozenset(HID_TO_LINUX_KEYCODE.values())

EVDEV_MISSING_MESSAGE = (
    "[info] capture clavier Linux indisponible : module evdev absent "
    "(python -m pip install -e '.[linux]' ou pip install evdev) — "
    "bridge actif sans capture"
)
INPUT_PERMISSION_MESSAGE = (
    "[info] capture clavier Linux indisponible : /dev/input illisible "
    "(permission refusée). Ajoutez l'utilisateur au groupe input : "
    "sudo usermod -aG input $USER puis reconnectez la session (ou règle udev "
    "TAG+=\"uaccess\") — bridge actif sans capture"
)
NO_KEYBOARD_MESSAGE = (
    "[info] capture clavier Linux (evdev) : aucun clavier lisible dans "
    "/dev/input (bridge actif sans capture)"
)


class LinuxKeyboardFilterState:
    """Filtre pur Linux (mêmes décisions que le filtre Windows)."""

    def __init__(
        self,
        geometry: GeometryTable,
        *,
        start_active: bool = False,
        is_system_modifier_down: Callable[[], bool] | None = None,
    ) -> None:
        self.geometry = geometry
        self.music_active = bool(start_active)
        self.is_system_modifier_down = is_system_modifier_down
        sentinels = geometry.sentinels
        self._toggle_itemx = int(sentinels.itemx_pos)
        self._enter_keycode = self._keycode_for_hid(sentinels.enter_hid)
        self._exit_keycode = self._keycode_for_hid(sentinels.exit_hid)
        self._mods_down: set[int] = set()
        self._down_sentinels: set[int] = set()
        self._held_keys: set[int] = set()

        mapping: dict[int, int] = {}
        for key in geometry.play_keys():
            if key.itemx_pos == self._toggle_itemx or key.music_hid is None:
                continue
            code = HID_TO_LINUX_KEYCODE.get(key.music_hid)
            if code is None or code == LINUX_KEY_BACKSLASH:
                continue
            mapping[code] = key.itemx_pos
        self._keycode_to_itemx = mapping

    @staticmethod
    def _keycode_for_hid(hid: str) -> int:
        code = HID_TO_LINUX_KEYCODE.get(hid)
        if code is None:
            raise ValueError(f"code HID inconnu pour evdev: {hid!r}")
        return code

    @property
    def enter_keycode(self) -> int:
        return self._enter_keycode

    @property
    def exit_keycode(self) -> int:
        return self._exit_keycode

    def set_music_active(self, active: bool) -> None:
        new_state = bool(active)
        if new_state != self.music_active:
            self.music_active = new_state
            self._held_keys.clear()
            # Resynchronisation : relâches de sentinelles perdues.
            self._down_sentinels.clear()

    @property
    def safety_bypass(self) -> bool:
        """Vrai si Ctrl/Alt/Win est tenu : les touches repassent au système."""
        if self.is_system_modifier_down is not None:
            return bool(self.is_system_modifier_down())
        return bool(self._mods_down)

    def process_event(self, keycode: int, value: int) -> FilterResult:
        """Traite un événement EV_KEY (``value`` : 0 relâche, 1 appui, 2 répét.)."""
        code = int(keycode)
        val = int(value)

        # Tap court de ç : jamais avalé, dans aucun état.
        if code == LINUX_KEY_BACKSLASH:
            return FilterResult(consume=False)

        if code in LINUX_MODIFIER_KEYCODES:
            if val == 1:
                self._mods_down.add(code)
            elif val == 0:
                self._mods_down.discard(code)

        if code == self._enter_keycode:
            mode_change = None
            if val == 0:
                self._down_sentinels.discard(code)
            elif val == 1 and code not in self._down_sentinels:
                self._down_sentinels.add(code)
                if not self.music_active:
                    self.music_active = True
                    self._held_keys.clear()
                    self._down_sentinels.discard(self._exit_keycode)
                    mode_change = ModeChangeEvent(music_active=True)
            return FilterResult(consume=True, mode_change=mode_change)

        if code == self._exit_keycode:
            mode_change = None
            if val == 0:
                self._down_sentinels.discard(code)
            elif val == 1 and code not in self._down_sentinels:
                self._down_sentinels.add(code)
                if self.music_active:
                    self.music_active = False
                    self._held_keys.clear()
                    self._down_sentinels.discard(self._enter_keycode)
                    mode_change = ModeChangeEvent(music_active=False)
            return FilterResult(consume=True, mode_change=mode_change)

        if not self.music_active:
            return FilterResult(consume=False)

        itemx_pos = self._keycode_to_itemx.get(code)
        if itemx_pos is None or itemx_pos == self._toggle_itemx:
            return FilterResult(consume=False)

        if self.safety_bypass:
            # Soupape : les touches repassent au système. On relaie toutefois la
            # relâche d'une touche musicale déjà tenue pour éviter une note collée.
            if val == 0 and code in self._held_keys:
                self._held_keys.discard(code)
                return FilterResult(
                    consume=False,
                    event=KeyboardEvent(itemx_pos=itemx_pos, pressed=False),
                )
            return FilterResult(consume=False)

        if val == 2:
            # Répétition : consommée mais jamais retraduite.
            return FilterResult(consume=True)

        if val == 1:
            if code in self._held_keys:
                return FilterResult(consume=True)
            self._held_keys.add(code)
            return FilterResult(
                consume=True,
                event=KeyboardEvent(itemx_pos=itemx_pos, pressed=True),
            )

        if val == 0:
            if code not in self._held_keys:
                # Relâche inconnue (touche pressée avant le mode) : ignorée.
                return FilterResult(consume=True)
            self._held_keys.discard(code)
            return FilterResult(
                consume=True,
                event=KeyboardEvent(itemx_pos=itemx_pos, pressed=False),
            )

        return FilterResult(consume=False)


class EvdevKeyboardHook:
    """Thread evdev : écoute tous les claviers, grab seulement en mode musique."""

    def __init__(
        self,
        filter_state: Any,
        event_queue: Any,
        *,
        out: Callable[[str], None] | None = None,
        verbose: bool = False,
        input_dir: str = "/dev/input",
        device_paths_fn: Callable[[], Sequence[str]] | None = None,
        open_device_fn: Callable[[str], Any] | None = None,
        scan_interval_s: float = 1.0,
        f23_release_timeout_s: float = 0.5,
    ) -> None:
        self._filter = filter_state
        self._queue = event_queue
        self._out = out
        self._verbose = verbose
        self._input_dir = input_dir
        self._device_paths_fn = device_paths_fn or self._default_paths
        self._open_device_fn = open_device_fn or self._default_open
        self._scan_interval_s = scan_interval_s
        self._f23_release_timeout_s = f23_release_timeout_s

        self.status_message: str | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._devices: dict[str, Any] = {}
        self._failed_paths: set[str] = set()
        self._saw_event_paths = False
        self._permission_denied = False
        self._permission_announced = False
        self._grabbed_device: Any | None = None
        self._music_device: Any | None = None
        self._exit_device: Any | None = None
        self._pending_ungrab_deadline: float | None = None
        self._held_modifiers: set[int] = set()
        if getattr(self._filter, "is_system_modifier_down", None) is None:
            self._filter.is_system_modifier_down = self._system_modifier_down

    # --- Utilitaires -------------------------------------------------------

    def _default_paths(self) -> list[str]:
        return sorted(glob.glob(os.path.join(self._input_dir, "event*")))

    def _default_open(self, path: str) -> Any:
        if _evdev is None:
            raise RuntimeError("evdev indisponible")
        return _evdev.InputDevice(path, readonly=True)

    def _system_modifier_down(self) -> bool:
        return bool(self._held_modifiers)

    def _notify(self, message: str) -> None:
        if self._out is not None:
            self._out(message)

    def _notify_verbose(self, message: str) -> None:
        if self._verbose:
            self._notify(message)

    def _emit(self, payload: Any) -> None:
        try:
            self._queue.put_nowait(payload)
        except Exception:  # noqa: BLE001, S110 - file pleine : événement abandonné
            pass

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # --- Cycle de vie ------------------------------------------------------

    def start(self, timeout: float = 5.0) -> None:
        if self.running:
            return
        self.status_message = None
        self._stop_event.clear()
        if _evdev is None:
            self.status_message = EVDEV_MISSING_MESSAGE
            return

        self._scan_devices(announce=False)
        if self._devices:
            self.status_message = (
                "[info] capture clavier Linux (evdev) active : "
                f"{len(self._devices)} clavier(s) — F24/F23 bascule le mode musique"
            )
        elif self._permission_denied:
            self.status_message = INPUT_PERMISSION_MESSAGE
        else:
            self.status_message = NO_KEYBOARD_MESSAGE

        thread = threading.Thread(
            target=self._run, name="EvdevKeyboardHook", daemon=True
        )
        self._thread = thread
        thread.start()
        del timeout  # conservé pour parité d'API avec WinKeyboardHook

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
            self._thread = None
        self._cleanup_devices()

    def _cleanup_devices(self) -> None:
        if self._grabbed_device is not None:
            self._ungrab_device(self._grabbed_device)
        for device in list(self._devices.values()):
            self._close_device(device)
        self._devices.clear()
        self._failed_paths.clear()
        self._grabbed_device = None
        self._music_device = None
        self._exit_device = None
        self._pending_ungrab_deadline = None
        self._held_modifiers.clear()

    # --- Détection / hotplug ----------------------------------------------

    def _is_keyboard(self, device: Any) -> bool:
        try:
            capabilities = device.capabilities()
        except OSError:
            return False
        keys = capabilities.get(EV_KEY_TYPE, ())
        return bool(set(keys) & KEYBOARD_KEYCODES)

    def _close_device(self, device: Any) -> None:
        try:
            device.close()
        except (OSError, ValueError):
            pass

    def _scan_devices(self, *, announce: bool) -> None:
        try:
            paths = list(self._device_paths_fn())
        except OSError:
            paths = []
        if paths:
            self._saw_event_paths = True
        present = set(paths)
        self._failed_paths.intersection_update(present)
        for path in paths:
            if path in self._devices or path in self._failed_paths:
                continue
            try:
                device = self._open_device_fn(path)
            except PermissionError:
                self._record_permission_error(announce=announce)
                self._failed_paths.add(path)
                continue
            except OSError as exc:
                if getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM):
                    self._record_permission_error(announce=announce)
                self._failed_paths.add(path)
                continue
            if not self._is_keyboard(device):
                self._close_device(device)
                self._failed_paths.add(path)
                continue
            self._devices[path] = device
            self._notify_verbose(
                f"[kbd] clavier evdev ouvert : {getattr(device, 'name', path)} ({path})"
            )

    def _record_permission_error(self, *, announce: bool) -> None:
        self._permission_denied = True
        if announce and not self._permission_announced:
            self._permission_announced = True
            self._notify(INPUT_PERMISSION_MESSAGE)

    # --- Boucle de lecture -------------------------------------------------

    def _run(self) -> None:  # pragma: no cover - thread temps réel
        next_scan = time.monotonic() + self._scan_interval_s
        while not self._stop_event.is_set():
            now = time.monotonic()
            if now >= next_scan:
                self._scan_devices(announce=True)
                next_scan = now + self._scan_interval_s
            self._check_pending_ungrab(now)
            devices = list(self._devices.values())
            fds = [dev.fd for dev in devices if getattr(dev, "fd", None) is not None]
            if not fds:
                self._stop_event.wait(0.05)
                continue
            try:
                readable, _, _ = select.select(fds, [], [], 0.05)
            except (OSError, ValueError):
                self._drop_invalid_fds()
                continue
            for fd in readable:
                if self._stop_event.is_set():
                    break
                for device in devices:
                    if getattr(device, "fd", None) == fd:
                        self._read_device(device)
                        break

    def _drop_invalid_fds(self) -> None:
        for device in list(self._devices.values()):
            fd = getattr(device, "fd", None)
            valid = False
            if isinstance(fd, int) and fd >= 0:
                try:
                    os.fstat(fd)
                except OSError:
                    valid = False
                else:
                    valid = True
            if not valid:
                self._drop_device(device, "fd invalide")

    def _read_device(self, device: Any) -> None:
        try:
            events = device.read()
        except BlockingIOError:
            return
        except OSError:
            self._drop_device(device, "déconnecté")
            return
        for event in events or ():
            if getattr(event, "type", None) != EV_KEY_TYPE:
                continue
            self._handle_key_event(device, int(event.code), int(event.value))

    # --- Traitement des événements ----------------------------------------

    def _handle_key_event(self, device: Any, keycode: int, value: int) -> None:
        code = int(keycode)
        val = int(value)
        if code in LINUX_MODIFIER_KEYCODES:
            if val == 1:
                self._held_modifiers.add(code)
            elif val == 0:
                self._held_modifiers.discard(code)

        result = self._filter.process_event(code, val)

        if result.mode_change is not None:
            self._emit(result.mode_change)
            if result.mode_change.music_active:
                self._music_device = device
                self._exit_device = None
                self._pending_ungrab_deadline = None
                self._grab_device(device)
            else:
                self._music_device = None
                self._exit_device = self._grabbed_device or device
                self._pending_ungrab_deadline = (
                    time.monotonic() + self._f23_release_timeout_s
                )

        exit_keycode = getattr(
            self._filter, "exit_keycode", HID_TO_LINUX_KEYCODE["F23"]
        )
        if (
            code == exit_keycode
            and val == 0
            and self._pending_ungrab_deadline is not None
        ):
            self._release_exit_grab()

        if result.event is not None:
            self._emit(result.event)

        self._apply_safety_grab_state()

    def _grab_device(self, device: Any) -> None:
        if device is None or self._grabbed_device is device:
            return
        if self._grabbed_device is not None:
            self._ungrab_device(self._grabbed_device)
        try:
            device.grab()
        except OSError as exc:
            self._grabbed_device = None
            self._notify(
                f"[kbd] grab evdev impossible ({exc}) : les touches musicales "
                "peuvent fuiter vers le système"
            )
            return
        self._grabbed_device = device
        self._notify_verbose(
            f"[kbd] grab evdev : {getattr(device, 'name', getattr(device, 'path', '?'))}"
        )

    def _ungrab_device(self, device: Any) -> None:
        if device is None:
            return
        try:
            device.ungrab()
        except (OSError, ValueError):
            pass
        if self._grabbed_device is device:
            self._grabbed_device = None
        self._notify_verbose(
            f"[kbd] ungrab evdev : "
            f"{getattr(device, 'name', getattr(device, 'path', '?'))}"
        )

    def _release_exit_grab(self) -> None:
        if self._grabbed_device is not None:
            self._ungrab_device(self._grabbed_device)
        self._exit_device = None
        self._pending_ungrab_deadline = None

    def _check_pending_ungrab(self, now: float) -> None:
        deadline = self._pending_ungrab_deadline
        if deadline is not None and now >= deadline:
            self._release_exit_grab()

    def _apply_safety_grab_state(self) -> None:
        if not getattr(self._filter, "music_active", False):
            return
        if getattr(self._filter, "safety_bypass", False):
            if self._grabbed_device is not None:
                self._ungrab_device(self._grabbed_device)
                self._notify_verbose(
                    "[kbd] soupape modificateur : grab relâché (touches au système)"
                )
            return
        if (
            self._grabbed_device is None
            and self._music_device is not None
            and self._pending_ungrab_deadline is None
        ):
            self._grab_device(self._music_device)

    def _drop_device(self, device: Any, reason: str) -> None:
        path = next(
            (item for item, opened in self._devices.items() if opened is device),
            getattr(device, "path", "?"),
        )
        self._devices.pop(path, None)
        was_grabbed = self._grabbed_device is device
        if was_grabbed:
            self._grabbed_device = None
        if self._music_device is device:
            self._music_device = None
        if self._exit_device is device:
            self._exit_device = None
        self._close_device(device)  # libère automatiquement EVIOCGRAB
        if was_grabbed and getattr(self._filter, "music_active", False):
            self._filter.set_music_active(False)
            self._emit(ModeChangeEvent(music_active=False))
            self._pending_ungrab_deadline = None
        self._notify(f"[kbd] périphérique evdev {path} {reason} (hotplug actif)")
