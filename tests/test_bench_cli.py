from __future__ import annotations

from collections import deque

import pytest

from clavicore_bridge.geometry import GeometryTable, default_geometry_path
from clavicore_bridge.hid_transport import BridgeTransport
from clavicore_bridge.protocol import (
    MsgType,
    ProtocolError,
    decode_out_report,
    encode_protocol_error,
    encode_status,
)
from clavicore_bridge.win_keyboard_hook import (
    FilterResult,
    KeyboardEvent,
    KeyboardFilterState,
    LLKHF_INJECTED,
    LLKHF_UP,
    ModeChangeEvent,
)

from clavicore_bridge.cli import main, run_bench


class FakeClavicoreTransport(BridgeTransport):
    """Simulateur fidèle d'ADR-0033 (jamais d'écho PHYS_KEY_EVENTS)."""

    def __init__(self, fail_after_reads=None, stale_status_before_host_off=False):
        self._open = False
        self.host_kbd = False
        self.virt: set[int] = set()
        self.queue: deque[bytes] = deque()
        self.sent: list[bytes] = []
        self.reads = 0
        self.fail_after_reads = fail_after_reads
        self.stale_status_before_host_off = stale_status_before_host_off

    def open(self):  # pragma: no cover - simple
        self._open = True

    def close(self):  # pragma: no cover - simple
        self._open = False

    @property
    def connected(self):  # pragma: no cover - simple
        return self._open

    def _status_report(self) -> bytes:
        return encode_status(
            host_kbd=self.host_kbd,
            keymap_pos_count=84,
            virt_held=len(self.virt),
        )

    def send_report(self, report: bytes) -> None:
        self.sent.append(bytes(report))
        try:
            decoded = decode_out_report(report)
        except ProtocolError as exc:
            self.queue.append(encode_protocol_error(exc.rejected_type, exc.reason))
            return
        if decoded.msg_type is MsgType.VIRT_KEY_EVENTS:
            if self.host_kbd:
                self.queue.append(encode_protocol_error(int(MsgType.VIRT_KEY_EVENTS), 5))
            else:
                for event in decoded.key_events:
                    if event.pressed:
                        self.virt.add(event.position)
                    else:
                        self.virt.discard(event.position)
        elif decoded.msg_type is MsgType.VIRT_RELEASE_ALL:
            self.virt.clear()
        elif decoded.msg_type is MsgType.GET_STATUS:
            self.queue.append(self._status_report())
        elif decoded.msg_type is MsgType.SET_HOST_KBD:
            new_state = bool(decoded.host_kbd_enabled)
            if (
                self.stale_status_before_host_off
                and self.host_kbd
                and not new_state
            ):
                # Simule un STATUS spontané de la transition précédente resté
                # en file avant le STATUS de sortie attendu.
                self.queue.append(
                    encode_status(host_kbd=True, keymap_pos_count=84)
                )
            self.host_kbd = new_state
            self.queue.append(self._status_report())

    def read_report(self, timeout_ms: int = 100):
        self.reads += 1
        if self.fail_after_reads is not None and self.reads > self.fail_after_reads:
            raise RuntimeError("panne simulée du transport")
        if not self.queue:
            return None
        return self.queue.popleft()


def _types(sent):
    return [report[1] for report in sent]


def test_bench_full_sequence_non_interactive():
    transport = FakeClavicoreTransport()
    run_bench(transport, pos=40, non_interactive=True, timeout=0.5, out=lambda _: None)
    assert not transport.host_kbd
    types = _types(transport.sent)
    assert int(MsgType.VIRT_RELEASE_ALL) in types
    assert types.count(int(MsgType.SET_HOST_KBD)) >= 2
    # Les deux dernières trames du finally sont RELEASE_ALL puis SET_HOST_KBD(0).
    assert transport.sent[-2][1] == int(MsgType.VIRT_RELEASE_ALL)
    assert transport.sent[-1][1] == int(MsgType.SET_HOST_KBD)
    assert transport.sent[-1][3] == 0


def test_bench_finally_on_error():
    transport = FakeClavicoreTransport(fail_after_reads=1)
    try:
        run_bench(transport, pos=40, non_interactive=True, timeout=0.5, out=lambda _: None)
    except RuntimeError as exc:
        assert "panne simulée" in str(exc)
    else:  # pragma: no cover - le test doit échouer
        raise AssertionError("l'erreur simulée aurait dû se propager")
    assert transport.sent[-2][1] == int(MsgType.VIRT_RELEASE_ALL)
    assert transport.sent[-1][1] == int(MsgType.SET_HOST_KBD)
    assert transport.sent[-1][3] == 0


def test_bench_ignores_stale_status_before_host_off():
    transport = FakeClavicoreTransport(stale_status_before_host_off=True)
    run_bench(transport, pos=40, non_interactive=True, timeout=0.5, out=lambda _: None)
    assert transport.host_kbd is False


# --- KeyboardFilterState -----------------------------------------------------

ENTER_SCAN = 0x76
EXIT_SCAN = 0x6E
SCAN_A = 0x1E
SCAN_ESC = 0x01
VK_F24 = 0x87
VK_F23 = 0x86
VK_LCONTROL = 0xA2
SCAN_LCONTROL = 0x1D


def make_filter(start_active=False) -> KeyboardFilterState:
    geometry = GeometryTable.load(default_geometry_path())
    return KeyboardFilterState(geometry, start_active=start_active)


def test_filter_inactive_ignores_mapped_keys():
    state = make_filter()
    result = state.process_event(0x41, SCAN_A, 0)
    assert result.consume is False
    assert result.event is None


def test_filter_sentinels_toggle_and_are_consumed():
    state = make_filter()
    enter = state.process_event(VK_F24, ENTER_SCAN, 0)
    assert enter.consume is True and state.music_active
    release_enter = state.process_event(VK_F24, ENTER_SCAN, LLKHF_UP)
    assert release_enter.consume is True

    assert state.process_event(0x41, SCAN_A, 0) == FilterResult(
        consume=True, event=KeyboardEvent(itemx_pos=0, pressed=True)
    )
    assert state.process_event(0x41, SCAN_A, LLKHF_UP).event == KeyboardEvent(0, False)

    exit_result = state.process_event(VK_F23, EXIT_SCAN, 0)
    assert exit_result.consume is True
    assert state.music_active is False
    assert state.process_event(0x41, SCAN_A, 0).consume is False


def test_filter_unmapped_key_is_not_consumed():
    state = make_filter(start_active=True)
    assert state.process_event(0x1B, SCAN_ESC, 0).consume is False


def test_filter_ignores_injected_events():
    state = make_filter(start_active=True)
    result = state.process_event(0x41, SCAN_A, LLKHF_INJECTED)
    assert result.consume is False
    assert result.event is None


def test_filter_safety_valve_on_ctrl():
    state = make_filter(start_active=True)
    state.process_event(VK_LCONTROL, SCAN_LCONTROL, 0)
    assert state.safety_bypass
    blocked = state.process_event(0x41, SCAN_A, 0)
    assert blocked.consume is False
    assert blocked.event is None
    state.process_event(VK_LCONTROL, SCAN_LCONTROL, LLKHF_UP)
    assert not state.safety_bypass
    allowed = state.process_event(0x41, SCAN_A, 0)
    assert allowed.consume is True
    assert allowed.event == KeyboardEvent(0, True)


@pytest.mark.parametrize("vk", [0xA4, 0xA5, 0x5B, 0x5C])
def test_filter_safety_valve_alt_and_win(vk):
    state = make_filter(start_active=True)
    state.process_event(vk, 0x38, 0)
    assert state.safety_bypass
    blocked = state.process_event(0x41, SCAN_A, 0)
    assert blocked.consume is False
    assert blocked.event is None
    state.process_event(vk, 0x38, LLKHF_UP)
    assert not state.safety_bypass
    assert state.process_event(0x41, SCAN_A, 0).consume is True


def test_filter_sentinels_still_work_with_ctrl_held():
    state = make_filter()
    state.process_event(VK_LCONTROL, SCAN_LCONTROL, 0)
    enter = state.process_event(VK_F24, ENTER_SCAN, 0)
    assert enter.consume is True
    assert state.music_active is True


def test_filter_mode_change_events():
    state = make_filter()
    enter = state.process_event(VK_F24, ENTER_SCAN, 0)
    assert enter.mode_change == ModeChangeEvent(music_active=True)
    # Un second F24 ne re-déclenche pas de transition.
    assert state.process_event(VK_F24, ENTER_SCAN, 0).mode_change is None

    exit_event = state.process_event(VK_F23, EXIT_SCAN, 0)
    assert exit_event.mode_change == ModeChangeEvent(music_active=False)
    assert state.process_event(VK_F23, EXIT_SCAN, 0).mode_change is None


def test_filter_system_modifier_callback_overrides_fallback():
    geometry = GeometryTable.load(default_geometry_path())
    down = {"value": False}
    state = KeyboardFilterState(
        geometry,
        start_active=True,
        is_system_modifier_down=lambda: down["value"],
    )
    assert not state.safety_bypass
    down["value"] = True
    assert state.safety_bypass
    assert state.process_event(0x41, SCAN_A, 0).consume is False
    down["value"] = False
    assert state.process_event(0x41, SCAN_A, 0).consume is True


# --- CLI (smokes sans matériel) ---------------------------------------------

def test_cli_keycodes_smoke(capsys):
    assert main(["keycodes"]) == 0
    output = capsys.readouterr().out
    assert "cle_d" in output
    assert "host_kbd" in output


def test_cli_keycodes_all_smoke(capsys):
    assert main(["keycodes", "--all"]) == 0
    output = capsys.readouterr().out
    assert "t_temp_st_l_up" in output


def test_cli_send_dry_run_smoke(capsys):
    assert main(["send", "t_glob_up", "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert "[dry-run] press pos 76" in output
    assert "[dry-run] release pos 76" in output


def test_cli_send_modifier_combo_dry_run_smoke(capsys):
    assert main(["send", "cle_d", "re", "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert "[dry-run] press pos 83" in output
    assert "[dry-run] press pos 2" in output
    assert "[dry-run] release pos 83" in output


def test_cli_inspect_keymap_smoke(capsys):
    assert main(["inspect-keymap"]) == 0
    output = capsys.readouterr().out
    assert "itemx 45 -> clav 71" in output
    assert "clav 36" in output
    assert "clav 84" in output
