from __future__ import annotations

from pathlib import Path

from clavicore_bridge.geometry import default_keymap_path
from clavicore_bridge.keymap_parser import (
    DEFAULT_KEYCODE_CATALOG,
    NONE_SYMBOL,
    default_keycode_header_path,
    parse_keycode_catalog,
    parse_keymap,
    parse_keymap_text,
    strip_comments,
)


def test_real_keymap_c_parses():
    table = parse_keymap(default_keymap_path())
    assert len(table.base) == 84
    assert set(table.base) == set(range(1, 85))
    assert table.symbol(61) == NONE_SYMBOL
    assert table.symbol(72) == NONE_SYMBOL
    assert table.is_none(61) and table.is_none(72)
    # Positions câblées réelles lues depuis keymap.c (aucune position figée ici).
    assert table.symbol(1) == "t_oct_l_down"
    assert table.symbol(25) == "n_dod4"
    assert table.symbol(84) == "maint"

    assert len(table.combos) == 2
    assert table.combos[0].positions == (76, 81)
    assert table.combos[0].count == 2
    assert table.combos[0].binding == "untranspose"
    assert table.combos[0].timeout_ms == 50
    assert table.combos[1].positions == (73, 84)
    assert table.combos[1].binding == "maint"
    assert table.combos[1].timeout_ms == 200


def test_symbol_lookup_helpers():
    table = parse_keymap(default_keymap_path())

    assert table.positions_for_symbol("cle_d") == [83]
    assert table.positions_for_symbol("host_kbd") == []

    assigned = table.assigned_symbols()
    assert NONE_SYMBOL not in assigned
    assert assigned["cle_d"] == [83]
    assert assigned["t_oct_l_down"] == [1]

    combos = table.combos_for_symbol("untranspose")
    assert len(combos) == 1
    assert combos[0].positions == (76, 81)
    assert table.combos_for_symbol("t_glob_up") == []


def test_keycode_header_path_and_catalog_parsing():
    header = default_keycode_header_path(default_keymap_path())
    assert header.name == "keycode.h"
    assert header.exists()

    catalog = parse_keycode_catalog(header)
    for name in ("alt_b", "cle_d", "t_temp_st_l_up", "midi_send_16", "host_kbd"):
        assert name in catalog
    assert "n_do4" in catalog
    assert NONE_SYMBOL not in catalog
    assert not any(name.startswith("KEYCODE_") for name in catalog)


def test_keycode_catalog_fallback_when_header_missing(tmp_path: Path):
    missing = tmp_path / "keycode.h"
    catalog = parse_keycode_catalog(missing)

    assert catalog == set(DEFAULT_KEYCODE_CATALOG)
    assert "alt_b" in catalog
    assert "onoff_din_in_solenoid" in catalog
    assert "n_do4" not in catalog


def test_comments_are_stripped():
    text = """
    // [99] = n_do1 garbage
    /* [98] = n_re1 garbage */
    [1] = a, // trailing
    [2] = b, /* inline */
    """
    assert "[99]" not in strip_comments(text)
    assert "[98]" not in strip_comments(text)
    assert "garbage" not in strip_comments(text)


def test_synthetic_keymap_with_spacing_variants():
    text = """
    static const uint16_t base_layer[KEYMAP_POSITION_COUNT + 1u] = {
        [0] = none,
        [1]=n_do4,        // commentaire
        [ 2 ] = /* inline */ n_re4,
        [3]   =   n_mi4,
        [10] = t_oct_l_up,
    };
    static const uint8_t combo_1_positions[] = { 76u, 81u };
    static const uint8_t combo_2_positions[] = {73u,84u};
    static const keymap_combo_t combo_table[] = {
        { .positions = combo_1_positions, .count = 2u,
          .timeout_ms = 50u,  .binding = untranspose },
        { .positions = combo_2_positions, .count = 2u,
          .timeout_ms = 200u, .binding = maint },
        { NULL, 0u, 0u, none },
    };
    """
    table = parse_keymap_text(text)
    assert table.base == {1: "n_do4", 2: "n_re4", 3: "n_mi4", 10: "t_oct_l_up"}
    assert [combo.positions for combo in table.combos] == [(76, 81), (73, 84)]
    assert table.combos[0].timeout_ms == 50
    assert table.combos[1].binding == "maint"
