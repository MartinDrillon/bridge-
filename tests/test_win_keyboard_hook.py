from __future__ import annotations

from clavicore_bridge.geometry import (
    HID_TO_SCANCODE,
    GeometryTable,
    default_geometry_path,
)
from clavicore_bridge.win_keyboard_hook import (
    BACKSLASH_KEY,
    BACKSLASH_SCANCODE,
    LLKHF_INJECTED,
    LLKHF_UP,
    VK_F23,
    VK_F24,
    VK_LCONTROL,
    KeyboardEvent,
    KeyboardFilterState,
)


def make_filter(*, active: bool = False) -> KeyboardFilterState:
    geometry = GeometryTable.load(default_geometry_path())
    return KeyboardFilterState(geometry, start_active=active)


def test_c_tap_pass_through_outside_and_in_music_mode():
    for active in (False, True):
        f = make_filter(active=active)
        press = f.process_event(0, BACKSLASH_SCANCODE, 0)
        assert press.consume is False
        assert press.event is None
        assert press.mode_change is None
        assert f.music_active is active
        release = f.process_event(0, BACKSLASH_SCANCODE, LLKHF_UP)
        assert release.consume is False
        assert release.event is None
        assert release.mode_change is None
        assert f.music_active is active


def test_c_tap_never_enters_music_mode_and_is_never_mapped():
    f = make_filter(active=False)
    f.process_event(0, BACKSLASH_SCANCODE, 0)
    f.process_event(0, BACKSLASH_SCANCODE, LLKHF_UP)
    assert f.music_active is False
    assert BACKSLASH_KEY not in f._scancode_to_itemx
    assert all(itemx != 11 for itemx in f._scancode_to_itemx.values())

    # La touche N (HID N, scan 0x31) reste une touche de jeu (itemx 14), pas 11.
    f.set_music_active(True)
    g_neu = f.process_event(0, 0x31, 0)
    assert g_neu.event == KeyboardEvent(itemx_pos=14, pressed=True)


def test_all_45_windows_music_codes_map_and_never_itemx_11():
    geometry = GeometryTable.load(default_geometry_path())
    f = make_filter(active=True)
    mapped = set()
    for key in geometry.play_keys():
        assert key.music_hid is not None
        scan = HID_TO_SCANCODE[key.music_hid]
        assert (scan, key.win_extended) != BACKSLASH_KEY
        press = f.process_event(0, scan, 0)
        assert press.consume is True
        assert press.event == KeyboardEvent(key.itemx_pos, True)
        release = f.process_event(0, scan, LLKHF_UP)
        assert release.consume is True
        assert release.event == KeyboardEvent(key.itemx_pos, False)
        mapped.add(key.itemx_pos)
    assert len(mapped) == 45
    assert 11 not in mapped
    assert set(f._scancode_to_itemx.values()) == mapped


def test_f24_f23_repeats_release_flags_and_state_resync():
    f = make_filter()
    # F24 appui unique -> entrée musique.
    r = f.process_event(0, 0x76, 0)
    assert r.consume is True
    assert r.mode_change is not None and r.mode_change.music_active is True
    assert f.music_active is True
    # Répétition d'appui F24 : pas de nouvelle transition.
    assert f.process_event(0, 0x76, 0).mode_change is None
    assert f.music_active is True
    # Relâche F24 : jamais de transition.
    assert f.process_event(0, 0x76, LLKHF_UP).mode_change is None
    assert f.music_active is True

    # F24 injecté ignoré.
    injected = f.process_event(VK_F24, 0x76, LLKHF_INJECTED)
    assert injected.consume is False
    assert injected.mode_change is None
    assert f.music_active is True

    # F23 appui -> sortie ; répétition ignorée ; relâche neutre.
    r = f.process_event(0, 0x6E, 0)
    assert r.consume is True
    assert r.mode_change is not None and r.mode_change.music_active is False
    assert f.music_active is False
    assert f.process_event(0, 0x6E, 0).mode_change is None
    assert f.process_event(0, 0x6E, LLKHF_UP).mode_change is None
    assert f.music_active is False
    # F23 hors mode reste consommé sans transition.
    r = f.process_event(0, 0x6E, 0)
    assert r.consume is True and r.mode_change is None
    assert f.music_active is False

    # Reconnaissance de secours par VK (robuste aux flags/scan variables).
    f2 = make_filter()
    r = f2.process_event(VK_F24, 0x00, 0)
    assert r.mode_change is not None and r.mode_change.music_active is True
    r = f2.process_event(VK_F23, 0x00, 0)
    assert r.mode_change is not None and r.mode_change.music_active is False

    # Resynchronisation après un changement d'état console.
    f3 = make_filter()
    f3.set_music_active(True)
    assert f3.process_event(0, 0x76, 0).mode_change is None
    f3.set_music_active(False)
    r = f3.process_event(0, 0x76, LLKHF_UP)
    assert r.mode_change is None
    r = f3.process_event(0, 0x76, 0)
    assert r.mode_change is not None and r.mode_change.music_active is True


def test_safety_valve_lets_modifier_combinations_pass():
    f = make_filter(active=True)
    f.process_event(VK_LCONTROL, 0x1D, 0)
    assert f.safety_bypass is True
    r = f.process_event(0, 0x1E, 0)  # A en mode musique
    assert r.consume is False
    assert r.event is None
    f.process_event(VK_LCONTROL, 0x1D, LLKHF_UP)
    assert f.safety_bypass is False
    r = f.process_event(0, 0x1E, 0)
    assert r.consume is True
    assert r.event == KeyboardEvent(itemx_pos=0, pressed=True)

def test_lost_sentinel_release_is_resynchronized_and_backslash_extended_passes():
    f = make_filter()
    # F24 appui sans relâche perdue, puis F23 sortie...
    assert f.process_event(0, 0x76, 0).mode_change is not None
    assert f.process_event(0, 0x6E, 0).mode_change is not None
    # ... un nouvel appui F24 doit pouvoir ré-entrer.
    r = f.process_event(0, 0x76, 0)
    assert r.mode_change is not None and r.mode_change.music_active is True
    # F23 pressé sans relâche, puis nouveau cycle : la nouvelle sortie marche.
    assert f.process_event(0, 0x76, LLKHF_UP).mode_change is None
    assert f.process_event(0, 0x6E, 0).mode_change is not None
    assert f.process_event(0, 0x76, 0).mode_change is not None
    assert f.process_event(0, 0x6E, 0).mode_change is not None

    # Le tap de ç passe même si un pilote marque le flag extended.
    for flags in (0, 0x01, 0x01 | LLKHF_UP):
        r = f.process_event(0, BACKSLASH_SCANCODE, flags)
        assert r.consume is False
        assert r.event is None
