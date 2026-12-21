from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from clavicore_bridge.geometry import (
    GeometryTable,
    default_geometry_path,
    default_keymap_path,
)
from clavicore_bridge.hid_transport import BridgeTransport, TransportError
from clavicore_bridge.key_mapper import KeyMapper
from clavicore_bridge.keymap_parser import parse_keymap
from clavicore_bridge.protocol import MsgType
from clavicore_bridge.runtime import (
    BridgeRuntime,
    ConsoleCommandEvent,
    RuntimeOptions,
    make_keyboard_hook,
)
from clavicore_bridge.win_keyboard_hook import KeyboardEvent, ModeChangeEvent


class RecordingTransport(BridgeTransport):
    def __init__(self):
        self.sent: list[bytes] = []
        self.open_count = 0
        self.fail_send = False
        self.open_error: str | None = None
        self._connected = False

    def open(self) -> None:
        self.open_count += 1
        if self.open_error is not None:
            raise TransportError(self.open_error)
        self._connected = True

    def close(self) -> None:
        self._connected = False

    def send_report(self, report: bytes) -> None:
        if self.fail_send:
            raise TransportError("câble débranché")
        self.sent.append(bytes(report))

    def read_report(self, timeout_ms: int = 100):
        return None

    @property
    def connected(self) -> bool:
        return self._connected


def make_runtime(*, dry_run: bool = False, verbose: bool = False):
    geometry = GeometryTable.load(default_geometry_path())
    mapper = KeyMapper(geometry)
    keymap = parse_keymap(default_keymap_path())
    transport = RecordingTransport()
    outputs: list[str] = []
    runtime = BridgeRuntime(
        transport,
        geometry,
        mapper,
        keymap,
        options=RuntimeOptions(dry_run=dry_run, verbose=verbose),
        out=outputs.append,
    )
    return runtime, transport, outputs


def test_exit_music_purges_mapper_and_sends_release_all():
    runtime, transport, outputs = make_runtime()
    runtime._usb_connected = True

    runtime.event_queue.put(KeyboardEvent(itemx_pos=0, pressed=True))
    runtime.event_queue.put(ModeChangeEvent(music_active=False))
    runtime._drain_events()

    # La note tenue a bien été émise, puis purgée par la sortie musique.
    assert any(
        report[1] == int(MsgType.VIRT_KEY_EVENTS) and report[3] == 25
        for report in transport.sent
    )
    assert transport.sent[-1][1] == int(MsgType.VIRT_RELEASE_ALL)
    assert runtime.mapper.held_positions == ()
    assert any("[MODE] BEPO" in line for line in outputs)


def test_enter_music_prints_mode_message():
    runtime, transport, outputs = make_runtime()
    runtime._usb_connected = True
    runtime.event_queue.put(ModeChangeEvent(music_active=True))
    runtime._drain_events()
    assert any("[MODE] MUSIC ACTIVE" in line for line in outputs)
    assert transport.sent == []


def test_usb_disconnect_then_reconnect():
    runtime, transport, outputs = make_runtime()
    runtime._usb_connected = True
    transport.fail_send = True

    runtime.event_queue.put(KeyboardEvent(itemx_pos=0, pressed=True))
    runtime._pump_once()

    assert runtime._usb_connected is False
    assert runtime.mapper.held_positions == ()
    assert sum("[USB] Clavicore déconnecté" in line for line in outputs) == 1

    # Tant que l'USB est coupé, aucun nouveau message de déconnexion.
    runtime.event_queue.put(KeyboardEvent(itemx_pos=1, pressed=True))
    runtime._pump_once()
    assert sum("[USB] Clavicore déconnecté" in line for line in outputs) == 1

    transport.fail_send = False
    runtime._last_reconnect_attempt = 0.0
    runtime._try_reconnect()

    assert runtime._usb_connected is True
    assert any("[USB] Clavicore reconnecté" in line for line in outputs)
    assert transport.open_count == 1
    assert transport.sent[-1][1] == int(MsgType.GET_STATUS)


def test_initial_open_success_logs_usb_connected():
    runtime, transport, outputs = make_runtime()
    runtime._open_initial()
    assert runtime._usb_connected is True
    assert transport.open_count == 1
    assert any(line.startswith("[USB] Clavicore connecté") for line in outputs)


def test_initial_usb_failure_is_logged_clearly():
    runtime, transport, outputs = make_runtime(verbose=True)
    transport.open_error = "ouverture Raw HID impossible: Permission denied"
    runtime._open_initial()
    assert runtime._usb_connected is False
    assert any(
        "[USB] Clavicore Raw HID indisponible: "
        "ouverture Raw HID impossible: Permission denied" in line
        for line in outputs
    )
    assert any(
        line.startswith("[verbose] USB échec ouverture/reconnexion:")
        for line in outputs
    )


def test_reconnect_failures_logged_once_and_on_reason_change_without_spam():
    runtime, transport, outputs = make_runtime()
    transport.open_error = "Permission denied"
    for _ in range(4):
        runtime._last_reconnect_attempt = 0.0
        runtime._try_reconnect()
    unavailable = [
        line for line in outputs if "[USB] Clavicore Raw HID indisponible:" in line
    ]
    assert unavailable == ["[USB] Clavicore Raw HID indisponible: Permission denied"]
    assert runtime._usb_connected is False

    transport.open_error = "Clavicore Raw HID introuvable"
    runtime._last_reconnect_attempt = 0.0
    runtime._try_reconnect()
    unavailable = [
        line for line in outputs if "[USB] Clavicore Raw HID indisponible:" in line
    ]
    assert len(unavailable) == 2
    assert unavailable[-1].endswith("Clavicore Raw HID introuvable")

    transport.open_error = None
    runtime._last_reconnect_attempt = 0.0
    runtime._try_reconnect()
    assert runtime._usb_connected is True
    assert any("[USB] Clavicore reconnecté" in line for line in outputs)
    assert transport.sent[-1][1] == int(MsgType.GET_STATUS)

    # Après un succès, une nouvelle panne est de nouveau journalisée.
    transport.open_error = "Permission denied"
    runtime._usb_connected = False
    runtime._last_reconnect_attempt = 0.0
    runtime._try_reconnect()
    assert sum(
        line == "[USB] Clavicore Raw HID indisponible: Permission denied"
        for line in outputs
    ) == 2


def test_reconnect_respects_interval():
    runtime, transport, _ = make_runtime()
    runtime._usb_connected = False
    runtime._last_reconnect_attempt = 1e12  # tentative très récente
    before = transport.open_count
    runtime._try_reconnect()
    assert transport.open_count == before
    assert runtime._usb_connected is False


def test_console_event_music_off_and_release_all():
    runtime, _, outputs = make_runtime(dry_run=True)
    runtime.filter_state.set_music_active(True)

    runtime.event_queue.put(ConsoleCommandEvent("music off"))
    runtime.event_queue.put(ConsoleCommandEvent("release-all"))
    runtime._drain_events()

    assert runtime.filter_state.music_active is False
    assert any("[MODE] musique OFF" in line for line in outputs)
    assert any("[dry-run] VIRT_RELEASE_ALL" in line for line in outputs)


def test_console_send_and_unknown_keycode_do_not_crash():
    runtime, _, outputs = make_runtime(dry_run=True)

    runtime.execute_console_line("cle_d re")
    runtime.execute_console_line("cible_inconnue")

    assert any(line.startswith("[dry-run] press pos 83") for line in outputs)
    assert any("[console] erreur" in line for line in outputs)


def test_console_option_line_gives_clear_message_not_unknown_target():
    runtime, _, outputs = make_runtime(dry_run=True)

    runtime.execute_console_line("--verbose")

    assert any(
        line == "[console] '--verbose' est une option du lanceur "
        "(panneau Options), pas une commande du bridge."
        for line in outputs
    )
    assert not any("cible/keycode inconnu" in line for line in outputs)
    assert not any("[console] erreur" in line for line in outputs)


@pytest.mark.skipif(sys.platform == "win32", reason="hook Linux hors Windows")
def test_keyboard_hook_uses_evdev_on_linux():
    runtime, _, _ = make_runtime(dry_run=True)
    hook = make_keyboard_hook(runtime.filter_state, runtime.event_queue)
    if sys.platform.startswith("linux"):
        assert type(hook).__name__ == "EvdevKeyboardHook"
    else:
        assert type(hook).__name__ == "_NoopKeyboardHook"
    # Les tests de capture Linux utilisent des périphériques simulés.
    hook.stop()


def test_verbose_logs_detailed_events_without_default_noise():
    runtime, _transport, outputs = make_runtime()
    runtime._usb_connected = True
    runtime.event_queue.put(KeyboardEvent(itemx_pos=0, pressed=True))
    runtime.event_queue.put(ModeChangeEvent(music_active=False))
    runtime._drain_events()
    assert not any(line.startswith("[verbose]") for line in outputs)
    assert any("[MODE] BEPO" in line for line in outputs)

    runtime_v, transport_v, outputs_v = make_runtime(verbose=True)
    runtime_v._usb_connected = True
    runtime_v.event_queue.put(KeyboardEvent(itemx_pos=0, pressed=True))
    runtime_v.event_queue.put(ModeChangeEvent(music_active=False))
    runtime_v.event_queue.put(ConsoleCommandEvent("status"))
    runtime_v._drain_events()
    assert any(
        line.startswith("[verbose] clavier itemx=0 appui")
        for line in outputs_v
    )
    assert any(
        "[verbose] transition mode musique -> OFF" in line
        for line in outputs_v
    )
    assert any("[verbose] envoi virtuel:" in line for line in outputs_v)
    assert any("[verbose] console <- 'status'" in line for line in outputs_v)
    assert transport_v.sent and not any(
        line.startswith("[verbose]") for line in outputs
    )


@pytest.mark.skipif(sys.platform == "win32", reason="bridge run Linux sans capture")
def test_bridge_run_stays_active_on_linux():
    bridge_dir = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(bridge_dir / "src")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "clavicore_bridge",
            "run",
            "--dry-run",
            "--no-console",
        ],
        cwd=str(bridge_dir),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        time.sleep(0.6)
        assert proc.poll() is None, proc.communicate(timeout=1)[0].decode()
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
