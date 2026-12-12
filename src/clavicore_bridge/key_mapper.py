"""Traduction directe iteMX2 (0..45) -> Clavicore (1..84), sans sous-couche.

Aucune touche Fn, aucun verrouillage : les 45 touches `play` de `geometry.yaml`
jouent directement leur position Clavicore de base. Les positions tenues sont
arbitrées par un compteur de références par position afin qu'un maintien CLI
(`hold`/`release`) ne coupe jamais une position encore tenue par l'iteMX2.
"""

from __future__ import annotations

from collections import Counter
from typing import Dict, List, Sequence

from .geometry import GeometryTable, MAX_CLAVICORE_POS, MIN_CLAVICORE_POS
from .protocol import KeyEvent


class KeyMapper:
    """État des positions tenues, sources iteMX2 et CLI confondues."""

    def __init__(self, geometry: GeometryTable):
        self.geometry = geometry
        self._held_itemx: Dict[int, int] = {}
        self._cli_counts: Counter[int] = Counter()
        self._refcounts: Counter[int] = Counter()

    # --- Entrées iteMX2 --------------------------------------------------
    @property
    def held_itemx(self) -> Dict[int, int]:
        return dict(self._held_itemx)

    @property
    def held_positions(self) -> tuple[int, ...]:
        return tuple(sorted(pos for pos, count in self._refcounts.items() if count > 0))

    def handle_event(self, itemx_pos: int, pressed: bool) -> List[KeyEvent]:
        """Anti-repeat par `itemx_pos` et traduction directe vers Clavicore."""
        key = self.geometry.key(itemx_pos)
        if key.role != "play":
            return []
        position = key.clavicore_pos

        if pressed:
            if itemx_pos in self._held_itemx:
                return []
            self._held_itemx[itemx_pos] = position
            return self._acquire(position)

        previous = self._held_itemx.pop(itemx_pos, None)
        if previous is None:
            return []
        return self._release(previous)

    # --- Entrées CLI -----------------------------------------------------
    def hold_positions(self, positions: Sequence[int]) -> List[KeyEvent]:
        """Maintiens CLI : n'émet un appui que si la position était libre."""
        events: List[KeyEvent] = []
        for position in positions:
            _validate_position(position)
            self._cli_counts[position] += 1
            events.extend(self._acquire(position))
        return events

    def release_positions(self, positions: Sequence[int]) -> List[KeyEvent]:
        """Relâchements CLI : ne coupe que si plus aucune source ne tient."""
        events: List[KeyEvent] = []
        for position in positions:
            _validate_position(position)
            count = self._cli_counts.get(position, 0)
            if count <= 0:
                continue
            if count == 1:
                del self._cli_counts[position]
            else:
                self._cli_counts[position] = count - 1
            events.extend(self._release(position))
        return events

    def release_all(self) -> List[KeyEvent]:
        """Purge iteMX2 + CLI et retourne un relâchement par position tenue."""
        held = self.held_positions
        self._held_itemx.clear()
        self._cli_counts.clear()
        self._refcounts.clear()
        return [KeyEvent(position, False) for position in held]

    # --- Compteur de références -----------------------------------------
    def _acquire(self, position: int) -> List[KeyEvent]:
        count = self._refcounts.get(position, 0)
        self._refcounts[position] = count + 1
        return [] if count > 0 else [KeyEvent(position, True)]

    def _release(self, position: int) -> List[KeyEvent]:
        count = self._refcounts.get(position, 0)
        if count <= 0:
            return []
        if count == 1:
            del self._refcounts[position]
            return [KeyEvent(position, False)]
        self._refcounts[position] = count - 1
        return []


def _validate_position(position: int) -> None:
    if not MIN_CLAVICORE_POS <= position <= MAX_CLAVICORE_POS:
        raise ValueError(
            f"position Clavicore hors {MIN_CLAVICORE_POS}..{MAX_CLAVICORE_POS}: "
            f"{position}"
        )
