"""Test de cohérence croisée réel @zmk <-> @bridge <-> @clavicore.

Lit les vrais fichiers du dépôt : diteMX.keymap, geometry.yaml, keymap.c et
keycode.h.
"""

from __future__ import annotations

import re

from clavicore_bridge.geometry import (
    GeometryTable,
    default_ditex_keymap_path,
    default_geometry_path,
    default_keymap_path,
)
from clavicore_bridge.keymap_parser import (
    default_keycode_header_path,
    parse_keycode_catalog,
    parse_keymap,
)

LAYER_NAMES = ("default_layer", "lower_layer", "raise_layer", "music_layer")
EXPECTED_COMBOS = 22

_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT_RE = re.compile(r"//[^\n]*")
_LAYER_RE = re.compile(
    r"([A-Za-z_]\w*_layer)\s*\{\s*bindings\s*=\s*<([^>]*)>", re.DOTALL
)
_COMBO_CALL_RE = re.compile(r"(?m)^\s*COMBO\(")
_NOTE_TOKEN_RE = re.compile(
    r"\b(?:n_[a-z]+[0-9]|t_oct_[a-z_]+|t_glob_[a-z]+|alt_[a-z]+|temp_[a-z]+|cle_[a-z]+)\b"
)


def strip_dts_comments(text: str) -> str:
    text = _BLOCK_COMMENT_RE.sub("", text)
    return _LINE_COMMENT_RE.sub("", text)


def split_bindings(body: str) -> list[list[str]]:
    bindings: list[list[str]] = []
    current: list[str] | None = None
    for token in body.split():
        if token.startswith("&"):
            if current is not None:
                bindings.append(current)
            current = [token]
        elif current is not None:
            current.append(token)
    if current is not None:
        bindings.append(current)
    return bindings


def ditex_layers() -> dict[str, list[list[str]]]:
    text = strip_dts_comments(default_ditex_keymap_path().read_text(encoding="utf-8"))
    layers = {
        name: split_bindings(body) for name, body in _LAYER_RE.findall(text)
    }
    return layers


def test_four_layers_with_46_bindings():
    layers = ditex_layers()
    for name in LAYER_NAMES:
        assert name in layers, f"couche {name} absente"
        assert len(layers[name]) == 46, f"{name}: {len(layers[name])} bindings"


def test_music_layer_codes_match_geometry():
    geometry = GeometryTable.load(default_geometry_path())
    music = ditex_layers()["music_layer"]

    assert music[11][0] == "&exit_music"
    codes = set()
    for itemx_pos, binding in enumerate(music):
        key = geometry.key(itemx_pos)
        if itemx_pos == 11:
            assert key.role == "toggle_music_layer"
            assert key.music_hid is None
            continue
        assert binding[0] == "&kp", f"pos {itemx_pos}: {binding}"
        code = binding[1]
        assert code == key.music_hid, f"pos {itemx_pos}: {code} != {key.music_hid}"
        codes.add(code)

    play_codes = {key.music_hid for key in geometry.play_keys()}
    assert len(codes) == 45
    assert codes == play_codes
    assert len(play_codes) == 45


def test_toggle_binding_and_sentinels():
    geometry = GeometryTable.load(default_geometry_path())
    default = ditex_layers()["default_layer"]
    assert default[11][0] == "&to_music"
    assert default[11][1:] == ["0", "BP_CCED"]

    assert geometry.sentinels.enter_hid == "F24"
    assert geometry.sentinels.enter_scancode == 0x76
    assert geometry.sentinels.exit_hid == "F23"
    assert geometry.sentinels.exit_scancode == 0x6E
    assert geometry.sentinels.itemx_pos == 11

    text = strip_dts_comments(default_ditex_keymap_path().read_text(encoding="utf-8"))
    assert re.search(r"#define\s+music\s+3\b", text)
    assert re.search(
        r"enter_music_macro\s*:\s*enter_music_macro\s*\{[^}]*&kp F24", text, re.DOTALL
    )
    assert re.search(
        r"exit_music_macro\s*:\s*exit_music_macro\s*\{[^}]*&kp F23", text, re.DOTALL
    )
    for behavior in ("to_music", "exit_music"):
        assert re.search(
            rf"{behavior}\s*:\s*{behavior}\s*\{{[^}}]*tapping-term-ms\s*=\s*<350>",
            text,
            re.DOTALL,
        ), f"{behavior} sans tapping-term 350"


def test_22_combos_restricted_to_bureautic_layers():
    text = strip_dts_comments(default_ditex_keymap_path().read_text(encoding="utf-8"))
    assert len(_COMBO_CALL_RE.findall(text)) == EXPECTED_COMBOS
    assert re.search(
        r"layers\s*=\s*<\s*default\s+lower\s+raise\s*>", text
    ), "restriction layers = <default lower raise> absente"


def test_geometry_base_alignment():
    geometry = GeometryTable.load(default_geometry_path())
    expected_ranges = (
        ((0, 11), (25, 36)),
        ((12, 23), (37, 48)),
        ((24, 35), (49, 60)),
        ((36, 40), (62, 66)),
        ((41, 45), (67, 71)),
    )
    for (itemx_start, itemx_end), (clav_start, clav_end) in expected_ranges:
        assert itemx_end - itemx_start == clav_end - clav_start
        for itemx_pos in range(itemx_start, itemx_end + 1):
            offset = itemx_pos - itemx_start
            assert geometry.clavicore_for_itemx(itemx_pos) == clav_start + offset


def test_geometry_has_no_fn_or_lock_and_45_play_keys():
    geometry = GeometryTable.load(default_geometry_path())

    play_keys = geometry.play_keys()
    assert len(play_keys) == 45
    assert {key.itemx_pos for key in play_keys} == set(range(46)) - {11}

    assert geometry.key(11).role == "toggle_music_layer"
    assert geometry.key(40).clavicore_pos == 66
    assert geometry.key(45).clavicore_pos == 71


def test_real_keymap_and_keycode_header_parse():
    keymap = parse_keymap(default_keymap_path())
    catalog = parse_keycode_catalog(default_keycode_header_path(default_keymap_path()))

    assert set(keymap.none_positions) == {61, 72}
    assigned = keymap.assigned_symbols()
    assert assigned["cle_d"] == [83]
    assert assigned["alt_b"] == [75]

    for symbol in assigned:
        if symbol.startswith("n_"):
            continue
        assert symbol in catalog, f"{symbol} absent de keycode.h"

    for combo in keymap.combos:
        assert combo.binding in catalog, f"combo {combo.binding} absent de keycode.h"

    assert "t_temp_st_l_up" in catalog
    assert "t_temp_st_l_up" not in assigned
    assert "host_kbd" in catalog
    assert "host_kbd" not in assigned


def test_no_musical_notes_in_bridge_zmk_files():
    for path in (default_geometry_path(), default_ditex_keymap_path()):
        text = path.read_text(encoding="utf-8")
        match = _NOTE_TOKEN_RE.search(text)
        assert match is None, f"note musicale {match.group(0)!r} dans {path}"
