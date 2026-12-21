from __future__ import annotations

from collections import deque

import pytest

from clavicore_bridge.geometry import (
    GeometryTable,
    default_geometry_path,
    default_keymap_path,
)
from clavicore_bridge.hid_transport import BridgeTransport
from clavicore_bridge.key_mapper import KeyMapper
from clavicore_bridge.keycode_commands import (
    ConsoleCommand,
    ConsoleOptionError,
    KeycodeCommandError,
    execute_send,
    parse_console_line,
    resolve_target,
)
from clavicore_bridge.keymap_parser import (
    KeymapCombo,
    KeymapTable,
    default_keycode_header_path,
    parse_keycode_catalog,
    parse_keymap,
)
from clavicore_bridge.protocol import (
    MsgType,
    decode_out_report,
    encode_status,
)


class RecordingTransport(BridgeTransport):
    def __init__(self, incoming: list[bytes] | None = None):
        self.sent: list[bytes] = []
        self.incoming: deque[bytes] = deque(incoming or [])
        self._connected = False

    def open(self) -> None:
        self._connected = True

    def close(self) -> None:
        self._connected = False

    def send_report(self, report: bytes) -> None:
        self.sent.append(bytes(report))

    def read_report(self, timeout_ms: int = 100):
        return self.incoming.popleft() if self.incoming else None

    @property
    def connected(self) -> bool:
        return self._connected


def noop_sleep(_seconds: float) -> None:
    return None


@pytest.fixture(scope="module")
def keymap() -> KeymapTable:
    return parse_keymap(default_keymap_path())


@pytest.fixture(scope="module")
def catalog() -> set[str]:
    return parse_keycode_catalog(default_keycode_header_path(default_keymap_path()))


def decoded(transport: RecordingTransport):
    return [decode_out_report(report) for report in transport.sent]


def event_positions(transport: RecordingTransport):
    rows = []
    for message in decoded(transport):
        assert message.msg_type is MsgType.VIRT_KEY_EVENTS
        rows.append(tuple((event.position, event.pressed) for event in message.key_events))
    return rows


# --- resolve_target ---------------------------------------------------------

def test_resolve_direct_positions(keymap, catalog):
    for token in ("13", "pos:13", "pos=13"):
        target = resolve_target(token, keymap, catalog)
        assert target.positions == (13,)
        assert target.via_combo is False

    assert resolve_target("84", keymap, catalog).positions == (84,)

    for token in ("0", "85", "pos:85", "pos=0"):
        with pytest.raises(KeycodeCommandError):
            resolve_target(token, keymap, catalog)


def test_resolve_symbols_and_natural_notes(keymap, catalog):
    assert resolve_target("cle_d", keymap, catalog).positions == (83,)
    assert resolve_target("alt_b", keymap, catalog).positions == (75,)
    assert resolve_target("do", keymap, catalog).positions == (3,)
    assert resolve_target("re", keymap, catalog).positions == (2,)
    assert resolve_target("mi", keymap, catalog).label == "n_mi4"


def test_resolve_combo_binding_only():
    combo = KeymapCombo(
        name="combo_1",
        positions=(76, 81),
        count=2,
        timeout_ms=50,
        binding="untranspose",
    )
    synthetic = KeymapTable(base={1: "n_do4"}, combos=(combo,))

    target = resolve_target("untranspose", synthetic, {"untranspose"})
    assert target.positions == (76, 81)
    assert target.via_combo is True


def test_resolve_catalog_only_keycode_is_explicit(keymap, catalog):
    assert "t_temp_st_l_up" in catalog
    with pytest.raises(KeycodeCommandError) as info:
        resolve_target("t_temp_st_l_up", keymap, catalog)
    message = str(info.value)
    assert "non assigné" in message
    assert "keymap.c" in message

    with pytest.raises(KeycodeCommandError) as info:
        resolve_target("cible_inconnue", keymap, catalog)
    assert "inconnu" in str(info.value)


# --- execute_send -----------------------------------------------------------

def test_execute_tap_single_with_repeat(keymap, catalog):
    transport = RecordingTransport()
    execute_send(
        transport,
        keymap,
        ["cle_d"],
        catalog=catalog,
        repeat=2,
        sleep_fn=noop_sleep,
        out=lambda _: None,
    )
    assert event_positions(transport) == [
        ((83, True),),
        ((83, False),),
        ((83, True),),
        ((83, False),),
    ]


def test_execute_tap_modifier_sequence(keymap, catalog):
    transport = RecordingTransport()
    execute_send(
        transport,
        keymap,
        ["cle_d", "re"],
        catalog=catalog,
        sleep_fn=noop_sleep,
        out=lambda _: None,
    )
    assert event_positions(transport) == [
        ((83, True),),
        ((2, True),),
        ((2, False),),
        ((83, False),),
    ]


def test_execute_tap_releases_on_sleep_error(keymap, catalog):
    transport = RecordingTransport()

    def boom(_seconds: float) -> None:
        raise RuntimeError("interruption")

    with pytest.raises(RuntimeError):
        execute_send(
            transport,
            keymap,
            ["cle_d"],
            catalog=catalog,
            sleep_fn=boom,
            out=lambda _: None,
        )
    assert event_positions(transport)[-1] == ((83, False),)


def test_execute_release_all_purges_mapper(keymap, catalog):
    mapper = KeyMapper(GeometryTable.load(default_geometry_path()))
    mapper.handle_event(0, True)
    transport = RecordingTransport()

    execute_send(
        transport,
        keymap,
        ["release-all"],
        catalog=catalog,
        mapper=mapper,
        sleep_fn=noop_sleep,
        out=lambda _: None,
    )
    assert mapper.held_positions == ()
    assert decoded(transport)[0].msg_type is MsgType.VIRT_RELEASE_ALL


def test_execute_host_kbd_on_off(keymap, catalog):
    transport = RecordingTransport()
    execute_send(
        transport, keymap, ["host_kbd", "on"], catalog=catalog, out=lambda _: None
    )
    execute_send(
        transport, keymap, ["host_kbd", "off"], catalog=catalog, out=lambda _: None
    )
    messages = decoded(transport)
    assert messages[0].msg_type is MsgType.SET_HOST_KBD
    assert messages[0].host_kbd_enabled is True
    assert messages[1].host_kbd_enabled is False


def test_execute_host_kbd_toggles_from_status(keymap, catalog):
    assert keymap.positions_for_symbol("host_kbd") == []
    transport = RecordingTransport([encode_status(host_kbd=True, keymap_pos_count=84)])

    execute_send(
        transport, keymap, ["host_kbd"], catalog=catalog, out=lambda _: None
    )
    messages = decoded(transport)
    assert messages[0].msg_type is MsgType.GET_STATUS
    assert messages[-1].msg_type is MsgType.SET_HOST_KBD
    assert messages[-1].host_kbd_enabled is False


def test_execute_hold_release_modes_with_mapper(keymap, catalog):
    mapper = KeyMapper(GeometryTable.load(default_geometry_path()))
    transport = RecordingTransport()

    execute_send(
        transport,
        keymap,
        ["pos:25"],
        catalog=catalog,
        mode="hold",
        mapper=mapper,
        out=lambda _: None,
    )
    assert mapper.held_positions == (25,)
    assert event_positions(transport) == [((25, True),)]

    execute_send(
        transport,
        keymap,
        ["pos:25"],
        catalog=catalog,
        mode="release",
        mapper=mapper,
        out=lambda _: None,
    )
    assert mapper.held_positions == ()
    assert event_positions(transport)[-1] == ((25, False),)


def test_execute_dry_run_needs_no_transport(keymap, catalog):
    outputs: list[str] = []
    execute_send(
        None,
        keymap,
        ["cle_d", "re"],
        catalog=catalog,
        dry_run=True,
        sleep_fn=noop_sleep,
        out=outputs.append,
    )
    assert any(line == "[dry-run] press pos 83" for line in outputs)
    assert any(line == "[dry-run] release pos 83" for line in outputs)


# --- parse_console_line -----------------------------------------------------

@pytest.mark.parametrize(
    "line, expected",
    [
        ("", ConsoleCommand("noop")),
        ("help", ConsoleCommand("help")),
        ("?", ConsoleCommand("help")),
        ("status", ConsoleCommand("status")),
        ("list", ConsoleCommand("list", ())),
        ("keycodes all", ConsoleCommand("list", ("all",))),
        ("release-all", ConsoleCommand("release-all")),
        ("music off", ConsoleCommand("music", ("off",))),
        ("host_kbd on", ConsoleCommand("host_kbd", ("on",))),
        ("hold cle_d re", ConsoleCommand("hold", ("cle_d", "re"))),
        ("release cle_d", ConsoleCommand("release", ("cle_d",))),
        ("pos 13 x2", ConsoleCommand("pos", ("13",), 2)),
        ("cle_d re x3", ConsoleCommand("send", ("cle_d", "re"), 3)),
        ("t_glob_up", ConsoleCommand("send", ("t_glob_up",))),
    ],
)
def test_parse_console_line(line, expected):
    assert parse_console_line(line) == expected


@pytest.mark.parametrize(
    "line", ["hold", "release", "pos", "music", "host_kbd peut_etre", "pos 13 xx"]
)
def test_parse_console_line_rejects_malformed(line):
    with pytest.raises(KeycodeCommandError):
        parse_console_line(line)


def test_parse_console_line_rejects_launcher_option():
    with pytest.raises(ConsoleOptionError) as excinfo:
        parse_console_line("--verbose")
    assert "'--verbose' est une option du lanceur" in str(excinfo.value)
    assert "pas une commande du bridge" in str(excinfo.value)
