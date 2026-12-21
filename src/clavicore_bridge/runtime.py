"""Orchestration du compagnon PC : hook clavier -> KeyMapper -> Raw HID."""

from __future__ import annotations

import queue
import sys
import threading
import time
from dataclasses import dataclass
from typing import AbstractSet, Any, Callable, Optional, Sequence

from .geometry import GeometryTable
from .hid_transport import BridgeTransport, ClavicoreHidTransport, TransportError
from .key_mapper import KeyMapper
from .keycode_commands import (
    CONSOLE_HELP,
    ConsoleOptionError,
    KeycodeCommandError,
    execute_send,
    format_keycodes,
    parse_console_line,
)
from .keymap_parser import KeymapTable, parse_keycode_catalog
from .linux_keyboard_hook import EvdevKeyboardHook, LinuxKeyboardFilterState
from .protocol import (
    MAX_PAIRS,
    KeyEvent,
    PhysKeyEventsMessage,
    ProtocolError,
    ProtocolErrorMessage,
    StatusMessage,
    decode_in_report,
    encode_get_status,
    encode_virt_key_events,
    encode_virt_release_all,
)
from .win_keyboard_hook import (
    KeyboardEvent,
    KeyboardFilterState,
    ModeChangeEvent,
    WinKeyboardHook,
)

RECONNECT_INTERVAL_S = 1.0


@dataclass
class RuntimeOptions:
    start_active: bool = False
    dry_run: bool = False
    verbose: bool = False
    enable_console: bool = True


@dataclass(frozen=True)
class ConsoleCommandEvent:
    """Ligne saisie sur la console interactive de `run`."""

    line: str


def describe_key(
    geometry: GeometryTable, keymap: KeymapTable, clavicore_pos: int
) -> str:
    symbol = keymap.symbol(clavicore_pos)
    itemx = geometry.itemx_for_clavicore(clavicore_pos)
    if itemx is None:
        return f"pos {clavicore_pos:2d} {symbol:<12} (iteMX2 non mappé)"
    label = geometry.key(itemx).bepo_label
    return f"pos {clavicore_pos:2d} {symbol:<12} (iteMX2 {itemx:2d} {label})"


def describe_phys(message: PhysKeyEventsMessage, geometry: GeometryTable, keymap: KeymapTable) -> str:
    parts = []
    for event in message.events:
        state = "appui" if event.pressed else "relâche"
        parts.append(f"{state} {describe_key(geometry, keymap, event.position)}")
    return "PHYS_KEY_EVENTS: " + " | ".join(parts)


def describe_status(message: StatusMessage) -> str:
    flags = []
    if message.host_kbd:
        flags.append("host_kbd")
    if message.maintenance:
        flags.append("maintenance")
    if message.local_solenoids:
        flags.append("local_solenoids")
    if message.usb_midi_out:
        flags.append("usb_midi_out")
    flags_text = ",".join(flags) if flags else "aucun"
    return (
        f"STATUS: flags=0x{message.flags:02X} [{flags_text}] "
        f"keymap={message.keymap_pos_count} virt={message.virt_held} "
        f"phys={message.phys_held}"
    )


def describe_protocol_error(message: ProtocolErrorMessage) -> str:
    return (
        f"PROTOCOL_ERROR: rejected_type=0x{message.rejected_type:02X} "
        f"reason={message.reason}"
    )


FilterState = KeyboardFilterState | LinuxKeyboardFilterState


class _NoopKeyboardHook:
    """Hook inactif sur plateforme non prise en charge."""

    def __init__(self, filter_state: Any, event_queue: Any) -> None:
        self.filter_state = filter_state
        self.event_queue = event_queue
        self.status_message: str | None = (
            "[info] capture clavier indisponible sur cette plateforme "
            "(bridge actif sans capture)"
        )

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None


def make_filter_state(
    geometry: GeometryTable, *, start_active: bool = False
) -> FilterState:
    if sys.platform.startswith("linux"):
        return LinuxKeyboardFilterState(geometry, start_active=start_active)
    return KeyboardFilterState(geometry, start_active=start_active)


def make_keyboard_hook(
    filter_state: Any,
    event_queue: Any,
    *,
    out: Callable[[str], None] | None = None,
    verbose: bool = False,
) -> Any:
    if sys.platform == "win32":
        return WinKeyboardHook(filter_state, event_queue)
    if sys.platform.startswith("linux"):
        return EvdevKeyboardHook(
            filter_state, event_queue, out=out, verbose=verbose
        )
    return _NoopKeyboardHook(filter_state, event_queue)


class BridgeRuntime:
    def __init__(
        self,
        transport: BridgeTransport,
        geometry: GeometryTable,
        mapper: KeyMapper,
        keymap: KeymapTable,
        *,
        options: Optional[RuntimeOptions] = None,
        filter_state: Optional[FilterState] = None,
        event_queue: Optional["queue.SimpleQueue[Any]"] = None,
        catalog: Optional[AbstractSet[str]] = None,
        out: Callable[[str], None] = print,
    ):
        self.transport = transport
        self.geometry = geometry
        self.mapper = mapper
        self.keymap = keymap
        self.options = options or RuntimeOptions()
        self.filter_state: FilterState = (
            filter_state
            if filter_state is not None
            else make_filter_state(
                geometry, start_active=self.options.start_active
            )
        )
        self.event_queue: "queue.SimpleQueue[Any]" = event_queue or queue.SimpleQueue()
        self.catalog: AbstractSet[str] = (
            catalog if catalog is not None else parse_keycode_catalog()
        )
        self.out = out
        self._usb_connected = False
        self._last_reconnect_attempt = 0.0
        self._last_usb_error: Optional[str] = None
        self._console_stop = threading.Event()
        self._console_thread: Optional[threading.Thread] = None

    # --- Journal détaillé -------------------------------------------------
    def _verbose(self, message: str) -> None:
        if self.options.verbose:
            self.out(f"[verbose] {message}")

    # --- Envoi -----------------------------------------------------------
    def send_events(self, events: Sequence[KeyEvent]) -> None:
        if not events:
            return
        self._verbose(
            "envoi virtuel: "
            + ", ".join(
                f"{'press' if event.pressed else 'release'} pos {event.position}"
                for event in events
            )
        )
        if self.options.dry_run:
            for event in events:
                state = "press" if event.pressed else "release"
                self.out(f"[dry-run] {state} {describe_key(self.geometry, self.keymap, event.position)}")
            return
        items = list(events)
        for start in range(0, len(items), MAX_PAIRS):
            batch = items[start:start + MAX_PAIRS]
            self.transport.send_report(encode_virt_key_events(batch))

    # --- Console interactive --------------------------------------------
    def execute_console_line(self, line: str) -> None:
        """Traite une ligne de console sans jamais faire tomber la boucle."""
        self._verbose(f"console <- {line!r}")
        try:
            command = parse_console_line(line)
            self._run_console_command(command.name, command.args, command.repeat)
        except ConsoleOptionError as exc:
            self._verbose(f"console option refusée: {exc}")
            self.out(f"[console] {exc}")
        except (KeycodeCommandError, TransportError) as exc:
            self._verbose(f"console erreur: {exc}")
            self.out(f"[console] erreur: {exc}")

    def _run_console_command(
        self, name: str, args: Sequence[str], repeat: int
    ) -> None:
        if name == "noop":
            return
        if name == "help":
            self.out(CONSOLE_HELP)
            return
        if name == "status":
            if self.options.dry_run or not self._usb_connected:
                self.out("[console] STATUS indisponible (dry-run ou USB déconnecté)")
                return
            self.transport.send_report(encode_get_status())
            self.out("[console] GET_STATUS envoyé")
            return
        if name == "list":
            include_all = any(arg.lower() == "all" for arg in args)
            for line in format_keycodes(
                self.keymap, self.catalog, include_unassigned=include_all
            ):
                self.out(line)
            return
        if name == "music":
            active = bool(args) and args[0].lower() == "on"
            self.filter_state.set_music_active(active)
            if active:
                self.out("[MODE] musique ON")
                return
            self.mapper.release_all()
            if self.options.dry_run:
                self.out("[MODE] musique OFF (dry-run)")
            elif self._usb_connected:
                self.transport.send_report(encode_virt_release_all())
                self.out("[MODE] musique OFF (VIRT_RELEASE_ALL envoyé)")
            else:
                self.out("[MODE] musique OFF (purge locale)")
            return
        if name == "release-all":
            execute_send(
                self.transport,
                self.keymap,
                ["release-all"],
                catalog=self.catalog,
                mapper=self.mapper,
                dry_run=self.options.dry_run,
                out=self.out,
            )
            return
        if name == "host_kbd":
            targets = ["host_kbd", *args]
            execute_send(
                self.transport,
                self.keymap,
                targets,
                catalog=self.catalog,
                dry_run=self.options.dry_run,
                out=self.out,
            )
            return
        if name in ("hold", "release"):
            execute_send(
                self.transport,
                self.keymap,
                args,
                catalog=self.catalog,
                mode=name,
                mapper=self.mapper,
                dry_run=self.options.dry_run,
                out=self.out,
            )
            return
        if name == "pos":
            execute_send(
                self.transport,
                self.keymap,
                [f"pos:{args[0]}"],
                catalog=self.catalog,
                repeat=repeat,
                dry_run=self.options.dry_run,
                out=self.out,
            )
            return
        if name == "send":
            execute_send(
                self.transport,
                self.keymap,
                args,
                catalog=self.catalog,
                repeat=repeat,
                dry_run=self.options.dry_run,
                out=self.out,
            )
            return
        raise KeycodeCommandError(f"commande console inconnue: {name}")

    def _console_available(self) -> bool:
        if not self.options.enable_console:
            return False
        stream = sys.stdin
        if stream is None:
            return False
        try:
            return bool(stream.isatty())
        except (AttributeError, ValueError):
            return False

    def _start_console(self) -> None:
        if not self._console_available() or self._console_thread is not None:
            return
        self._console_stop.clear()
        thread = threading.Thread(
            target=self._console_loop, name="BridgeConsole", daemon=True
        )
        self._console_thread = thread
        thread.start()
        self.out("[console] active (help pour la liste des commandes)")

    def _console_loop(self) -> None:  # pragma: no cover - dépend du TTY
        stream = sys.stdin
        while not self._console_stop.is_set():
            try:
                line = stream.readline()
            except (OSError, ValueError):
                break
            if line == "":
                break
            if not line.strip():
                continue
            try:
                self.event_queue.put_nowait(
                    ConsoleCommandEvent(line.rstrip("\r\n"))
                )
            except Exception:
                break

    def _stop_console(self) -> None:
        self._console_stop.set()
        thread = self._console_thread
        if thread is not None and not thread.is_alive():
            self._console_thread = None

    # --- Transitions de mode --------------------------------------------
    def _handle_mode_change(self, event: ModeChangeEvent) -> None:
        self._verbose(
            f"transition mode musique -> {'ON' if event.music_active else 'OFF'}"
        )
        if event.music_active:
            self.out("[MODE] MUSIC ACTIVE (iteMX2 -> Clavicore)")
            return
        self.mapper.release_all()
        if self.options.dry_run:
            self.out("[MODE] BEPO (sortie musique, dry-run)")
            return
        if not self._usb_connected:
            self.out("[MODE] BEPO (sortie musique, USB déconnecté, purge locale)")
            return
        self.transport.send_report(encode_virt_release_all())
        self.out("[MODE] BEPO (sortie musique, VIRT_RELEASE_ALL envoyé)")

    # --- USB -------------------------------------------------------------
    def _handle_disconnect(self) -> None:
        was_connected = self._usb_connected
        self._usb_connected = False
        self.mapper.release_all()
        self._verbose("USB déconnecté (purge locale des positions tenues)")
        if was_connected:
            self.out("[USB] Clavicore déconnecté, attente reconnexion...")

    def _report_usb_unavailable(self, reason: str) -> None:
        detail = reason.strip() or "raison inconnue"
        if detail == self._last_usb_error:
            return
        self._last_usb_error = detail
        self.out(f"[USB] Clavicore Raw HID indisponible: {detail}")
        self._verbose(f"USB échec ouverture/reconnexion: {detail}")

    def _open_initial(self) -> None:
        if self.options.dry_run:
            return
        try:
            self.transport.open()
        except TransportError as exc:
            self._usb_connected = False
            self._report_usb_unavailable(str(exc))
            return
        self._usb_connected = True
        self._last_usb_error = None
        self._verbose("USB ouvert")
        self.out("[USB] Clavicore connecté")

    def _try_reconnect(self) -> None:
        if self.options.dry_run or self._usb_connected:
            return
        now = time.monotonic()
        if now - self._last_reconnect_attempt < RECONNECT_INTERVAL_S:
            return
        self._last_reconnect_attempt = now
        try:
            self.transport.open()
        except TransportError as exc:
            self._report_usb_unavailable(str(exc))
            return
        self._usb_connected = True
        self._last_usb_error = None
        self._verbose("USB reconnecté, GET_STATUS envoyé")
        self.out("[USB] Clavicore reconnecté")
        try:
            self.transport.send_report(encode_get_status())
        except TransportError as exc:
            self._usb_connected = False
            self._report_usb_unavailable(str(exc))

    # --- Boucle ----------------------------------------------------------
    def _drain_events(self) -> None:
        while True:
            try:
                item = self.event_queue.get_nowait()
            except queue.Empty:
                return
            if isinstance(item, ConsoleCommandEvent):
                self.execute_console_line(item.line)
                continue
            if isinstance(item, ModeChangeEvent):
                self._handle_mode_change(item)
                continue
            if not isinstance(item, KeyboardEvent):
                self._verbose(f"événement ignoré: {type(item).__name__}")
                continue
            self._verbose(
                f"clavier itemx={item.itemx_pos} "
                f"{'appui' if item.pressed else 'relâche'}"
            )
            if not self.options.dry_run and not self._usb_connected:
                self._verbose("clavier ignoré : USB déconnecté")
                continue  # USB coupé : on ignore les appuis (moteur déjà purgé)
            self.send_events(self.mapper.handle_event(item.itemx_pos, item.pressed))

    def _poll_transport(self) -> None:
        if self.options.dry_run or not self._usb_connected:
            return
        report = self.transport.read_report(timeout_ms=10)
        if report is None:
            return
        self._verbose(f"rapport IN ({len(report)} o): {report.hex(' ')}")
        try:
            message = decode_in_report(report)
        except ProtocolError as exc:
            self.out(f"trame IN invalide: {exc}")
            return
        if isinstance(message, PhysKeyEventsMessage):
            self.out(describe_phys(message, self.geometry, self.keymap))
        elif isinstance(message, StatusMessage):
            self.out(describe_status(message))
        elif isinstance(message, ProtocolErrorMessage):
            self.out(describe_protocol_error(message))

    def _pump_once(self) -> None:
        try:
            self._drain_events()
            self._poll_transport()
        except TransportError:
            self._handle_disconnect()

    def run(self) -> None:
        hook = make_keyboard_hook(
            self.filter_state,
            self.event_queue,
            out=self.out,
            verbose=self.options.verbose,
        )
        self._open_initial()
        self._verbose(
            f"options runtime: dry_run={self.options.dry_run} "
            f"verbose={self.options.verbose} "
            f"console={self.options.enable_console}"
        )
        self.out(
            "Bridge actif: "
            f"music={'ON' if self.filter_state.music_active else 'OFF'} "
            f"dry_run={self.options.dry_run} (Ctrl+C pour quitter)"
        )
        self._start_console()
        try:
            hook.start()
            status_message = getattr(hook, "status_message", None)
            if status_message:
                self.out(status_message)
            while True:
                if not self.options.dry_run and not self._usb_connected:
                    self._try_reconnect()
                self._pump_once()
                time.sleep(0.005)
        except KeyboardInterrupt:
            self.out("Arrêt demandé...")
        finally:
            self._stop_console()
            hook.stop()
            self.mapper.release_all()
            if not self.options.dry_run:
                if self._usb_connected:
                    try:
                        self.transport.send_report(encode_virt_release_all())
                    except TransportError:
                        pass
                try:
                    self.transport.close()
                except Exception:
                    pass


def build_runtime(
    *,
    geometry: GeometryTable,
    mapper: KeyMapper,
    keymap: KeymapTable,
    options: Optional[RuntimeOptions] = None,
    transport: Optional[BridgeTransport] = None,
    catalog: Optional[AbstractSet[str]] = None,
    out: Callable[[str], None] = print,
) -> BridgeRuntime:
    return BridgeRuntime(
        transport or ClavicoreHidTransport(),
        geometry,
        mapper,
        keymap,
        options=options,
        catalog=catalog,
        out=out,
    )
