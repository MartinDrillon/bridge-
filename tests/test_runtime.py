from __future__ import annotations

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
)
from clavicore_bridge.win_keyboard_hook import KeyboardEvent, ModeChangeEvent


class RecordingTransport(BridgeTransport):
    def __init__(self):
        self.sent: list[bytes] = []
        self.open_count = 0
        self.fail_send = False
        self._connected = False

    def open(self) -> None:
        self.open_count += 1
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


def make_runtime(*, dry_run: bool = False):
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
        options=RuntimeOptions(dry_run=dry_run),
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
