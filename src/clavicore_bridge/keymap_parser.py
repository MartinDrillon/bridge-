"""Parseur léger de `clavicore/firmware/clavier/src/keymap.c`.

Aucune position de keycode n'est figée ici (invariant 6) : la table lue est
retournée telle quelle par position canonique 1..84.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Set, Tuple

MIN_POSITION = 1
MAX_POSITION = 84
NONE_SYMBOL = "none"

_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT_RE = re.compile(r"//[^\n]*")
_BASE_LAYER_RE = re.compile(
    r"base_layer\s*\[[^\]]*\]\s*=\s*\{(?P<body>.*?)\}\s*;", re.DOTALL
)
_BASE_ENTRY_RE = re.compile(
    r"\[\s*(\d+)\s*\]\s*=\s*([A-Za-z_][A-Za-z0-9_]*)"
)
_ARRAY_RE = re.compile(
    r"static\s+const\s+uint8_t\s+(\w+)\s*\[\s*\]\s*=\s*\{([^}]*)\}"
)
_COMBO_TABLE_RE = re.compile(
    r"combo_table\s*\[\s*\]\s*=\s*\{(?P<body>.*?)\}\s*;", re.DOTALL
)
_COMBO_ENTRY_RE = re.compile(r"\{(?P<body>[^{}]*)\}")
_KEYCODE_HEX_RE = re.compile(
    r"^\s*#define\s+([A-Za-z_]\w*)\s+0x[0-9A-Fa-f]+u\s*$", re.MULTILINE
)
_KEYCODE_NOTE_RE = re.compile(
    r"^\s*#define\s+(n_[A-Za-z0-9_]+)\s+KEYCODE_STORAGE_NOTE\(", re.MULTILINE
)

#: Banque non-note de `keycode.h`, utilisée si l'en-tête est introuvable.
DEFAULT_KEYCODE_CATALOG: frozenset[str] = frozenset(
    {
        "alt_b", "alt_d", "cle_b", "cle_d", "temp_b", "temp_d",
        "t_glob_up", "t_glob_down",
        "t_oct_l_up", "t_oct_l_down", "t_oct_r_up", "t_oct_r_down",
        "t_temp_st_l_up", "t_temp_st_l_down",
        "t_temp_st_r_up", "t_temp_st_r_down",
        "t_temp_oct_l_up", "t_temp_oct_l_down",
        "t_temp_oct_r_up", "t_temp_oct_r_down",
        "untranspose", "maint", "get_uid",
        "onoff_solenoid", "onoff_usb_out", "onoff_din_out",
        "onoff_usb_in_solenoid", "onoff_din_in_solenoid",
        *(f"midi_listen_{channel}" for channel in range(1, 17)),
        *(f"midi_send_{channel}" for channel in range(1, 17)),
        "host_kbd",
    }
)


class KeymapParseError(Exception):
    """keymap.c illisible ou structure inattendue."""


@dataclass(frozen=True)
class KeymapCombo:
    name: str
    positions: Tuple[int, ...]
    count: int
    timeout_ms: int
    binding: str


#: Ancien nom conservé pour les imports existants.
Combo = KeymapCombo


@dataclass(frozen=True)
class KeymapTable:
    base: Mapping[int, str]
    combos: Tuple[KeymapCombo, ...]

    def symbol(self, position: int) -> str:
        return self.base.get(position, NONE_SYMBOL)

    def is_none(self, position: int) -> bool:
        return self.symbol(position) == NONE_SYMBOL

    @property
    def none_positions(self) -> Tuple[int, ...]:
        return tuple(
            pos for pos in range(MIN_POSITION, MAX_POSITION + 1)
            if self.is_none(pos)
        )

    def positions_for_symbol(self, symbol: str) -> List[int]:
        """Positions de `base_layer` portant ce symbole, triées."""
        return sorted(pos for pos, name in self.base.items() if name == symbol)

    def combos_for_symbol(self, symbol: str) -> List[KeymapCombo]:
        """Combos dont le binding C est ce symbole."""
        return [combo for combo in self.combos if combo.binding == symbol]

    def assigned_symbols(self) -> Dict[str, List[int]]:
        """Symboles de `base_layer` (hors `none`) -> positions triées."""
        assigned: Dict[str, List[int]] = {}
        for position in sorted(self.base):
            symbol = self.base[position]
            if symbol == NONE_SYMBOL:
                continue
            assigned.setdefault(symbol, []).append(position)
        return assigned


def strip_comments(text: str) -> str:
    text = _BLOCK_COMMENT_RE.sub("", text)
    text = _LINE_COMMENT_RE.sub("", text)
    return text


def _parse_uint_list(body: str) -> Tuple[int, ...]:
    return tuple(int(value) for value in re.findall(r"\d+", body))


def parse_keymap_text(text: str) -> KeymapTable:
    stripped = strip_comments(text)

    base_match = _BASE_LAYER_RE.search(stripped)
    if base_match is None:
        raise KeymapParseError("base_layer introuvable")
    base: Dict[int, str] = {}
    for pos_text, symbol in _BASE_ENTRY_RE.findall(base_match.group("body")):
        position = int(pos_text)
        if position == 0:
            continue  # sentinelle d'indexation C, hors positions canoniques
        if not MIN_POSITION <= position <= MAX_POSITION:
            raise KeymapParseError(f"position {position} hors 1..84 dans base_layer")
        if position in base:
            raise KeymapParseError(f"position {position} déclarée deux fois dans base_layer")
        base[position] = symbol
    if not base:
        raise KeymapParseError("base_layer vide")

    arrays: Dict[str, Tuple[int, ...]] = {
        name: _parse_uint_list(body)
        for name, body in _ARRAY_RE.findall(stripped)
    }

    combos: List[Combo] = []
    table_match = _COMBO_TABLE_RE.search(stripped)
    if table_match is not None:
        for entry in _COMBO_ENTRY_RE.finditer(table_match.group("body")):
            body = entry.group("body")
            positions_match = re.search(r"\.positions\s*=\s*(\w+)", body)
            if positions_match is None:
                continue  # sentinelle { NULL, 0u, 0u, none }
            array_name = positions_match.group(1)
            positions = arrays.get(array_name)
            if positions is None:
                raise KeymapParseError(f"tableau de positions inconnu: {array_name}")
            count_match = re.search(r"\.count\s*=\s*(\d+)", body)
            timeout_match = re.search(r"\.timeout_ms\s*=\s*(\d+)", body)
            binding_match = re.search(r"\.binding\s*=\s*(\w+)", body)
            count = int(count_match.group(1)) if count_match else len(positions)
            combos.append(
                Combo(
                    name=array_name.removesuffix("_positions"),
                    positions=positions,
                    count=count,
                    timeout_ms=int(timeout_match.group(1)) if timeout_match else 0,
                    binding=binding_match.group(1) if binding_match else "",
                )
            )

    return KeymapTable(base=dict(sorted(base.items())), combos=tuple(combos))


def parse_keymap(path: Path | str) -> KeymapTable:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise KeymapParseError(f"keymap.c introuvable: {path}") from exc
    return parse_keymap_text(text)


def default_keycode_header_path(keymap_path: Path | None = None) -> Path:
    """`keycode.h` situé à côté de `keymap.c`."""
    if keymap_path is None:
        from .geometry import default_keymap_path as _default_keymap_path

        keymap_path = _default_keymap_path()
    return Path(keymap_path).with_name("keycode.h")


def parse_keycode_catalog(path: Path | str | None = None) -> set[str]:
    """Noms de keycodes déclarés par `keycode.h` (sans `KEYCODE_*` ni `none`).

    Si l'en-tête est introuvable, retourne la banque non-note connue.
    """
    header = Path(path) if path is not None else default_keycode_header_path()
    try:
        text = header.read_text(encoding="utf-8")
    except FileNotFoundError:
        return set(DEFAULT_KEYCODE_CATALOG)

    names: Set[str] = set(_KEYCODE_HEX_RE.findall(text))
    names.update(_KEYCODE_NOTE_RE.findall(text))
    return {
        name
        for name in names
        if name != NONE_SYMBOL and not name.startswith("KEYCODE_")
    }
