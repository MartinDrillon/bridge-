"""Capture clavier Windows (WH_KEYBOARD_LL) et filtrage pur testable.

`KeyboardFilterState` ne touche jamais à Win32 : il décide, pour chaque
événement clavier, s'il faut le consommer et quel événement musical en déduire.
`WinKeyboardHook` se contente d'installer le hook et de déposer les événements
résolus dans une `SimpleQueue` (jamais d'I/O USB dans le callback).
"""

from __future__ import annotations

import queue
import sys
import threading
from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Mapping,
    Optional,
    Protocol,
    Set,
    Tuple,
)

from .geometry import ToggleSentinels

LLKHF_EXTENDED = 0x01
LLKHF_INJECTED = 0x10
LLKHF_UP = 0x80

VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_F23 = 0x86
VK_F24 = 0x87

# HID usage 0x31 (BACKSLASH, touche « ç » à l'appui bref en BÉPO) est traduit
# par Windows en scan code PS/2 Set 1 0x2B (non étendu). Il ne fait jamais
# partie des 45 codes HID de `music_layer` et doit toujours passer au système.
BACKSLASH_SCANCODE = 0x2B
BACKSLASH_KEY = (BACKSLASH_SCANCODE, False)

MODIFIER_VKS = frozenset(
    {VK_LCONTROL, VK_RCONTROL, VK_LMENU, VK_RMENU, VK_LWIN, VK_RWIN, VK_CONTROL, VK_MENU}
)

# VK interrogés en direct via GetAsyncKeyState (cas réel Windows).
SYSTEM_MODIFIER_VKS = (VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN)


class GeometryLike(Protocol):
    sentinels: ToggleSentinels

    @property
    def scancode_to_itemx(self) -> Mapping[Tuple[int, bool], int]: ...


@dataclass(frozen=True)
class KeyboardEvent:
    itemx_pos: int
    pressed: bool


@dataclass(frozen=True)
class ModeChangeEvent:
    """Transition d'état musique propagée jusqu'à `runtime.py`."""

    music_active: bool


@dataclass(frozen=True)
class FilterResult:
    consume: bool
    event: Optional[KeyboardEvent] = None
    mode_change: Optional[ModeChangeEvent] = None


class KeyboardFilterState:
    """Filtre pur : sentinelles, injection, soupape modificateurs, 45 touches."""

    def __init__(
        self,
        geometry: GeometryLike,
        *,
        start_active: bool = False,
        is_system_modifier_down: Optional[Callable[[], bool]] = None,
    ):
        self.geometry = geometry
        self.music_active = bool(start_active)
        self._mods_down: Set[int] = set()
        self.is_system_modifier_down = is_system_modifier_down
        sentinels = geometry.sentinels
        self._enter_key: Tuple[int, bool] = (
            int(sentinels.enter_scancode),
            bool(sentinels.win_extended),
        )
        self._exit_key: Tuple[int, bool] = (
            int(sentinels.exit_scancode),
            bool(sentinels.win_extended),
        )
        self._toggle_itemx = int(sentinels.itemx_pos)
        self._enter_down = False
        self._exit_down = False
        # Garde défensive : jamais de BACKSLASH (ç) ni de la touche bascule
        # (itemx 11) dans le mapping musical.
        self._scancode_to_itemx: Dict[Tuple[int, bool], int] = {
            key: itemx
            for key, itemx in geometry.scancode_to_itemx.items()
            if key[0] != BACKSLASH_SCANCODE and int(itemx) != self._toggle_itemx
        }

    def set_music_active(self, active: bool) -> None:
        new_state = bool(active)
        if new_state != self.music_active:
            self.music_active = new_state
            # Resynchronisation : une relâche de sentinelle perdue ne doit pas
            # bloquer la prochaine bascule.
            self._enter_down = False
            self._exit_down = False

    @property
    def safety_bypass(self) -> bool:
        """Vrai si Ctrl/Alt/Win est tenu : on laisse alors passer les touches."""
        if self.is_system_modifier_down is not None:
            return bool(self.is_system_modifier_down())
        return bool(self._mods_down)

    def process_event(self, vk: int, scan: int, flags: int) -> FilterResult:
        if flags & LLKHF_INJECTED:
            # Ne jamais réinjecter nos propres frappes dans la boucle musicale.
            return FilterResult(consume=False)

        pressed = not bool(flags & LLKHF_UP)
        extended = bool(flags & LLKHF_EXTENDED)
        key = (int(scan), extended)

        # Garde explicite de pass-through pour le tap court de ç (HID BACKSLASH
        # 0x31 / scan 0x2B) dans tous les états (hors mode et en mode musique),
        # quel que soit le flag extended rapporté par le pilote.
        if int(scan) == BACKSLASH_SCANCODE:
            return FilterResult(consume=False)

        if vk in MODIFIER_VKS:
            if pressed:
                self._mods_down.add(vk)
            else:
                self._mods_down.discard(vk)

        is_enter = key == self._enter_key or int(vk) == VK_F24
        if is_enter:
            mode_change = None
            if not pressed:
                self._enter_down = False
            elif not self._enter_down:
                self._enter_down = True
                if not self.music_active:
                    self.music_active = True
                    self._exit_down = False
                    mode_change = ModeChangeEvent(music_active=True)
            return FilterResult(consume=True, mode_change=mode_change)

        is_exit = key == self._exit_key or int(vk) == VK_F23
        if is_exit:
            mode_change = None
            if not pressed:
                self._exit_down = False
            elif not self._exit_down:
                self._exit_down = True
                if self.music_active:
                    self.music_active = False
                    self._enter_down = False
                    mode_change = ModeChangeEvent(music_active=False)
            return FilterResult(consume=True, mode_change=mode_change)

        if not self.music_active:
            return FilterResult(consume=False)

        if self.safety_bypass:
            # Soupape : ne jamais avaler Ctrl/Alt/Win + frappe en cours.
            return FilterResult(consume=False)

        itemx_pos = self._scancode_to_itemx.get(key)
        if itemx_pos is None or itemx_pos == self._toggle_itemx:
            return FilterResult(consume=False)

        return FilterResult(
            consume=True,
            event=KeyboardEvent(itemx_pos=itemx_pos, pressed=pressed),
        )


# --- Hook Windows (WH_KEYBOARD_LL) ------------------------------------------

WH_KEYBOARD_LL = 13
HC_ACTION = 0
WM_QUIT = 0x0012

if TYPE_CHECKING:
    import ctypes
    from ctypes import wintypes

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wintypes.DWORD),
            ("scanCode", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

if sys.platform == "win32":  # pragma: no cover - plateforme réelle
    import ctypes
    from ctypes import wintypes

    class KBDLLHOOKSTRUCT(ctypes.Structure):  # type: ignore[no-redef]
        _fields_ = [
            ("vkCode", wintypes.DWORD),
            ("scanCode", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]


class WinKeyboardHook:
    """Thread dédié avec boucle `GetMessageW` et arrêt propre `WM_QUIT`."""

    _filter: KeyboardFilterState
    _queue: queue.SimpleQueue
    _thread: threading.Thread | None
    _ready: threading.Event
    _thread_id: int | None
    _hook_handle: Any
    _proc_ref: Any
    _error: BaseException | None
    _user32: Any
    _kernel32: Any
    _hookproc_type: Any

    def __init__(self, filter_state: KeyboardFilterState, event_queue: "queue.SimpleQueue"):
        if sys.platform != "win32":  # pragma: no cover
            raise RuntimeError("WinKeyboardHook n'est disponible que sous Windows")
        self._filter = filter_state
        self._queue = event_queue
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._thread_id: Optional[int] = None
        self._hook_handle: Any = None
        self._proc_ref: Any = None
        self._error: Optional[BaseException] = None
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._configure_api()
        if self._filter.is_system_modifier_down is None:
            self._filter.is_system_modifier_down = self._system_modifier_down

    def _configure_api(self) -> None:  # pragma: no cover - Win32
        user32 = self._user32
        kernel32 = self._kernel32
        self._hookproc_type = ctypes.WINFUNCTYPE(  # type: ignore[attr-defined]
            ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
        )
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.SetWindowsHookExW.argtypes = [
            ctypes.c_int,
            self._hookproc_type,
            wintypes.HINSTANCE,
            wintypes.DWORD,
        ]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.CallNextHookEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        user32.GetMessageW.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = ctypes.c_ssize_t
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        user32.PostThreadMessageW.restype = wintypes.BOOL
        user32.PostThreadMessageW.argtypes = [
            wintypes.DWORD,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]

    def _system_modifier_down(self) -> bool:  # pragma: no cover - Win32
        for vk in SYSTEM_MODIFIER_VKS:
            if self._user32.GetAsyncKeyState(vk) & 0x8000:
                return True
        return False

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, timeout: float = 5.0) -> None:
        if self.running:
            return
        self._ready.clear()
        self._error = None
        self._thread = threading.Thread(target=self._run, name="WinKeyboardHook", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            raise RuntimeError("installation du hook clavier: délai dépassé")
        if self._error is not None:
            raise RuntimeError(f"installation du hook clavier: {self._error}")

    def stop(self, timeout: float = 2.0) -> None:
        thread = self._thread
        if thread is None:
            return
        if self._thread_id is not None:  # pragma: no cover - Win32
            self._user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        thread.join(timeout)
        self._thread = None
        self._thread_id = None

    # --- Interne ---------------------------------------------------------
    def _hook_proc(self, n_code: int, w_param: int, l_param: int) -> int:  # pragma: no cover
        if n_code == HC_ACTION:
            kb = ctypes.cast(
                ctypes.c_void_p(l_param), ctypes.POINTER(KBDLLHOOKSTRUCT)
            ).contents
            result = self._filter.process_event(
                int(kb.vkCode), int(kb.scanCode), int(kb.flags)
            )
            for payload in (result.event, result.mode_change):
                if payload is None:
                    continue
                try:
                    self._queue.put_nowait(payload)
                except Exception:
                    pass
            if result.consume:
                return 1
        return self._user32.CallNextHookEx(self._hook_handle, n_code, w_param, l_param)

    def _run(self) -> None:  # pragma: no cover - Win32
        try:
            self._thread_id = int(self._kernel32.GetCurrentThreadId())
            self._proc_ref = self._hookproc_type(self._hook_proc)
            module = self._kernel32.GetModuleHandleW(None)
            handle = self._user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._proc_ref, module, 0
            )
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
            self._hook_handle = handle
            self._ready.set()
            msg = wintypes.MSG()
            while True:
                result = self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result == 0 or result == -1:
                    break
                self._user32.TranslateMessage(ctypes.byref(msg))
                self._user32.DispatchMessageW(ctypes.byref(msg))
        except BaseException as exc:  # noqa: BLE001 - remonté via start()
            self._error = exc
            self._ready.set()
        finally:
            if self._hook_handle is not None:
                self._user32.UnhookWindowsHookEx(self._hook_handle)
                self._hook_handle = None
