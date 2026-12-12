"""Couche 1 : table géométrique fixe iteMX2 (0..45) <-> Clavicore (1..84).

Aucune note musicale ici. Les scan codes sont ceux de Windows (PS/2 Set 1).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

import yaml  # type: ignore[import-untyped]

EXPECTED_KEY_COUNT = 46
EXPECTED_ITEMX_POSITIONS = frozenset(range(EXPECTED_KEY_COUNT))
MIN_CLAVICORE_POS = 1
MAX_CLAVICORE_POS = 84

# Scan codes PS/2 Set 1 Windows (non étendus) pour les codes HID de music_layer.
HID_TO_SCANCODE: Mapping[str, int] = {
    "A": 0x1E, "B": 0x30, "C": 0x2E, "D": 0x20, "E": 0x12, "F": 0x21,
    "G": 0x22, "H": 0x23, "I": 0x17, "J": 0x24, "K": 0x25, "L": 0x26,
    "M": 0x32, "N": 0x31, "O": 0x18, "P": 0x19, "Q": 0x10, "R": 0x13,
    "S": 0x1F, "T": 0x14, "U": 0x16, "V": 0x2F, "W": 0x11, "X": 0x2D,
    "Y": 0x15, "Z": 0x2C,
    "N1": 0x02, "N2": 0x03, "N3": 0x04, "N4": 0x05, "N5": 0x06,
    "N6": 0x07, "N7": 0x08, "N8": 0x09, "N9": 0x0A,
    "F13": 0x64, "F14": 0x65, "F15": 0x66, "F16": 0x67, "F17": 0x68,
    "F18": 0x69, "F19": 0x6A, "F20": 0x6B, "F21": 0x6C, "F22": 0x6D,
    # Sentinelles de bascule (jamais émises par les 45 touches de jeu).
    "F23": 0x6E, "F24": 0x76,
}


class GeometryError(Exception):
    """Table geometry.yaml absente, illisible ou incohérente."""


@dataclass(frozen=True)
class ToggleSentinels:
    itemx_pos: int
    enter_hid: str
    enter_scancode: int
    exit_hid: str
    exit_scancode: int
    win_extended: bool


@dataclass(frozen=True)
class KeyGeometry:
    itemx_pos: int
    clavicore_pos: int
    hand: str
    row: int
    col: int
    bepo_label: str
    role: str
    music_hid: Optional[str]
    win_scancode: Optional[int]
    win_extended: bool


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise GeometryError(message)


def _as_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise GeometryError(f"{field} doit être un entier, reçu {value!r}")
    return value


class GeometryTable:
    """Table immuable avec index bidirectionnels."""

    def __init__(self, sentinels: ToggleSentinels, keys: Iterable[KeyGeometry]):
        self.sentinels = sentinels
        self.keys: Tuple[KeyGeometry, ...] = tuple(sorted(keys, key=lambda k: k.itemx_pos))
        self._by_itemx: Dict[int, KeyGeometry] = {k.itemx_pos: k for k in self.keys}
        self._itemx_to_clav: Dict[int, int] = {k.itemx_pos: k.clavicore_pos for k in self.keys}
        self._clav_to_itemx: Dict[int, int] = {k.clavicore_pos: k.itemx_pos for k in self.keys}
        self._scancode_to_itemx: Dict[Tuple[int, bool], int] = {
            (k.win_scancode, k.win_extended): k.itemx_pos
            for k in self.keys
            if k.win_scancode is not None
        }

    # --- Chargement ------------------------------------------------------
    @classmethod
    def load(cls, path: Path | str) -> "GeometryTable":
        path = Path(path)
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = yaml.safe_load(handle)
        except FileNotFoundError as exc:
            raise GeometryError(f"geometry.yaml introuvable: {path}") from exc
        except yaml.YAMLError as exc:
            raise GeometryError(f"geometry.yaml illisible: {exc}") from exc
        return cls.from_dict(data, source=str(path))

    @classmethod
    def from_dict(cls, data: object, source: str = "<dict>") -> "GeometryTable":
        if not isinstance(data, dict):
            raise GeometryError(f"{source}: objet YAML attendu")
        if data.get("version") != 1:
            raise GeometryError(f"{source}: version 1 attendue")

        raw_sentinels = data.get("toggle_sentinels")
        if not isinstance(raw_sentinels, dict):
            raise GeometryError(f"{source}: toggle_sentinels manquant")
        sentinels = ToggleSentinels(
            itemx_pos=_as_int(raw_sentinels.get("itemx_pos"), "sentinels.itemx_pos"),
            enter_hid=str(raw_sentinels.get("enter_hid")),
            enter_scancode=_as_int(raw_sentinels.get("enter_scancode"), "sentinels.enter_scancode"),
            exit_hid=str(raw_sentinels.get("exit_hid")),
            exit_scancode=_as_int(raw_sentinels.get("exit_scancode"), "sentinels.exit_scancode"),
            win_extended=bool(raw_sentinels.get("win_extended", False)),
        )

        raw_keys = data.get("keys")
        if not isinstance(raw_keys, list):
            raise GeometryError(f"{source}: liste keys manquante")
        if len(raw_keys) != EXPECTED_KEY_COUNT:
            raise GeometryError(
                f"{source}: {EXPECTED_KEY_COUNT} touches attendues, reçu {len(raw_keys)}"
            )

        keys: List[KeyGeometry] = []
        for raw in raw_keys:
            if not isinstance(raw, dict):
                raise GeometryError(f"{source}: entrée clé invalide")
            key = KeyGeometry(
                itemx_pos=_as_int(raw.get("itemx_pos"), "itemx_pos"),
                clavicore_pos=_as_int(raw.get("clavicore_pos"), "clavicore_pos"),
                hand=str(raw.get("hand")),
                row=_as_int(raw.get("row"), "row"),
                col=_as_int(raw.get("col"), "col"),
                bepo_label=str(raw.get("bepo_label")),
                role=str(raw.get("role")),
                music_hid=(None if raw.get("music_hid") is None else str(raw.get("music_hid"))),
                win_scancode=(
                    None if raw.get("win_scancode") is None
                    else _as_int(raw.get("win_scancode"), "win_scancode")
                ),
                win_extended=bool(raw.get("win_extended", False)),
            )
            keys.append(key)

        cls._validate(sentinels, keys, source)
        return cls(sentinels, keys)

    @staticmethod
    def _validate(sentinels: ToggleSentinels, keys: List[KeyGeometry], source: str) -> None:
        itemx = {k.itemx_pos for k in keys}
        _require(
            itemx == EXPECTED_ITEMX_POSITIONS,
            f"{source}: positions iteMX2 0..45 incomplètes/dupliquées: {sorted(itemx)}",
        )
        _require(
            len({k.clavicore_pos for k in keys}) == len(keys),
            f"{source}: positions Clavicore dupliquées",
        )
        _require(
            sentinels.itemx_pos in itemx,
            f"{source}: sentinelle itemx_pos {sentinels.itemx_pos} hors table",
        )
        _require(
            sentinels.enter_scancode == HID_TO_SCANCODE.get(sentinels.enter_hid, -1),
            f"{source}: enter_scancode incohérent avec {sentinels.enter_hid}",
        )
        _require(
            sentinels.exit_scancode == HID_TO_SCANCODE.get(sentinels.exit_hid, -1),
            f"{source}: exit_scancode incohérent avec {sentinels.exit_hid}",
        )

        scancodes: set[Tuple[int, bool]] = set()
        music_hids: set[str] = set()
        for key in keys:
            _require(
                MIN_CLAVICORE_POS <= key.clavicore_pos <= MAX_CLAVICORE_POS,
                f"{source}: clavicore_pos {key.clavicore_pos} hors 1..84",
            )
            _require(key.hand in ("left", "right"), f"{source}: hand invalide {key.hand!r}")
            _require(0 <= key.row <= 3, f"{source}: row {key.row} hors 0..3")
            _require(0 <= key.col <= 5, f"{source}: col {key.col} hors 0..5")

            if key.itemx_pos == sentinels.itemx_pos:
                _require(
                    key.role == "toggle_music_layer",
                    f"{source}: pos {key.itemx_pos} doit être toggle_music_layer",
                )
                _require(
                    key.music_hid is None and key.win_scancode is None,
                    f"{source}: pos {key.itemx_pos} ne doit émettre aucun code HID",
                )
                continue

            _require(
                key.role == "play",
                f"{source}: pos {key.itemx_pos} doit être role play",
            )
            music_hid = key.music_hid
            win_scancode = key.win_scancode
            _require(
                music_hid is not None,
                f"{source}: pos {key.itemx_pos} sans music_hid",
            )
            assert music_hid is not None
            _require(
                music_hid in HID_TO_SCANCODE,
                f"{source}: music_hid inconnu {music_hid!r}",
            )
            _require(
                win_scancode == HID_TO_SCANCODE[music_hid],
                f"{source}: win_scancode incohérent pour {music_hid}",
            )
            assert win_scancode is not None
            _require(
                music_hid not in music_hids,
                f"{source}: code HID dupliqué {music_hid}",
            )
            music_hids.add(music_hid)
            scancode_key = (win_scancode, key.win_extended)
            _require(
                scancode_key not in scancodes,
                f"{source}: scan code dupliqué {win_scancode:#04x}",
            )
            scancodes.add(scancode_key)

    # --- Lookups ---------------------------------------------------------
    def key(self, itemx_pos: int) -> KeyGeometry:
        try:
            return self._by_itemx[itemx_pos]
        except KeyError:
            raise GeometryError(f"itemx_pos inconnu: {itemx_pos}") from None

    def clavicore_for_itemx(self, itemx_pos: int) -> int:
        return self.key(itemx_pos).clavicore_pos

    def itemx_for_clavicore(self, clavicore_pos: int) -> Optional[int]:
        return self._clav_to_itemx.get(clavicore_pos)

    def itemx_for_scancode(self, scancode: int, extended: bool = False) -> Optional[int]:
        return self._scancode_to_itemx.get((scancode, extended))

    @property
    def scancode_to_itemx(self) -> Mapping[Tuple[int, bool], int]:
        return self._scancode_to_itemx

    def play_keys(self) -> Tuple[KeyGeometry, ...]:
        return tuple(k for k in self.keys if k.role == "play")


# --- Résolution des chemins du dépôt ----------------------------------------

def bridge_dir() -> Path:
    """`bridge/` (parents: clavicore_bridge -> src -> bridge)."""
    return Path(__file__).resolve().parents[2]


def repo_root() -> Path:
    return bridge_dir().parent


def default_config_dir() -> Path:
    return bridge_dir() / "config"


def default_geometry_path() -> Path:
    return default_config_dir() / "geometry.yaml"


def default_keymap_path() -> Path:
    return repo_root() / "clavicore" / "firmware" / "clavier" / "src" / "keymap.c"


def default_ditex_keymap_path() -> Path:
    return repo_root() / "zmk-config-itemMXdeux" / "config" / "diteMX.keymap"
