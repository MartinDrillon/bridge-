"""Résolution de cibles et envoi de keycodes/positions via le CLI.

Les positions restent libres (invariant 6) : tout est résolu en lisant
`keymap.c` et `keycode.h`, jamais depuis une table figée.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import AbstractSet, Callable, List, Optional, Sequence, Tuple

from .hid_transport import BridgeTransport
from .key_mapper import KeyMapper
from .keymap_parser import NONE_SYMBOL, KeymapTable
from .protocol import (
    MAX_PAIRS,
    KeyEvent,
    ProtocolError,
    StatusMessage,
    decode_in_report,
    encode_get_status,
    encode_set_host_kbd,
    encode_virt_key_events,
    encode_virt_release_all,
)

NATURAL_ROOTS = ("do", "re", "mi", "fa", "sol", "la", "si")
_NOTE_SYMBOL_RE = re.compile(r"^n_(?P<root>do|re|mi|fa|sol|la|si)(?P<octave>\d+)$")
_POSITION_RE = re.compile(r"^pos[:=](\d+)$")
_DIGITS_RE = re.compile(r"^\d+$")
_REPEAT_RE = re.compile(r"^x(\d+)$")
STATUS_TIMEOUT_S = 1.0
MAX_HOLD_MS = 60_000


class KeycodeCommandError(Exception):
    """Cible/keycode inconnu ou commande console invalide."""


class ConsoleOptionError(KeycodeCommandError):
    """Option du lanceur (`--…`) saisie dans la console du bridge."""


@dataclass(frozen=True)
class ResolvedTarget:
    token: str
    label: str
    positions: Tuple[int, ...]
    via_combo: bool = False


@dataclass(frozen=True)
class ConsoleCommand:
    name: str
    args: Tuple[str, ...] = ()
    repeat: int = 1


# --- Résolution --------------------------------------------------------------

def _validate_position(position: int) -> int:
    if not 1 <= position <= 84:
        raise KeycodeCommandError(
            f"position Clavicore hors 1..84: {position}"
        )
    return position


def _first_natural_position(keymap: KeymapTable, root: str) -> Optional[Tuple[int, str]]:
    for position in sorted(keymap.base):
        symbol = keymap.base[position]
        match = _NOTE_SYMBOL_RE.match(symbol)
        if match is not None and match.group("root") == root:
            return position, symbol
    return None


def resolve_target(
    token: str,
    keymap: KeymapTable,
    catalog: AbstractSet[str],
) -> ResolvedTarget:
    """Résout une cible CLI en positions Clavicore 1..84."""
    if not token:
        raise KeycodeCommandError("cible vide")

    position_match = _POSITION_RE.match(token)
    if position_match is not None:
        position = _validate_position(int(position_match.group(1)))
        symbol = keymap.symbol(position)
        label = symbol if symbol != NONE_SYMBOL else f"pos {position}"
        return ResolvedTarget(token, label, (position,))

    if _DIGITS_RE.match(token):
        position = _validate_position(int(token))
        symbol = keymap.symbol(position)
        label = symbol if symbol != NONE_SYMBOL else f"pos {position}"
        return ResolvedTarget(token, label, (position,))

    positions = keymap.positions_for_symbol(token)
    if positions:
        return ResolvedTarget(token, token, tuple(positions))

    combos = keymap.combos_for_symbol(token)
    if combos:
        combo = combos[0]
        return ResolvedTarget(token, f"{token} (combo)", combo.positions, via_combo=True)

    if token in NATURAL_ROOTS:
        natural = _first_natural_position(keymap, token)
        if natural is not None:
            position, symbol = natural
            return ResolvedTarget(token, symbol, (position,))

    if token in catalog:
        raise KeycodeCommandError(
            f"{token}: keycode connu du Clavicore (keycode.h) mais non assigné "
            "à une position ni à un combo dans keymap.c (ADR-0033 v1 déclenche "
            "via les positions 1..84 de keymap.c)"
        )

    raise KeycodeCommandError(f"cible/keycode inconnu: {token}")


# --- Envoi bas niveau --------------------------------------------------------

def _send_events(
    transport: Optional[BridgeTransport],
    events: Sequence[KeyEvent],
    *,
    dry_run: bool,
    out: Callable[[str], None],
) -> None:
    if not events:
        return
    if dry_run:
        for event in events:
            state = "press" if event.pressed else "release"
            out(f"[dry-run] {state} pos {event.position}")
        return
    if transport is None:
        raise KeycodeCommandError("transport Raw HID indisponible")
    items = list(events)
    for start in range(0, len(items), MAX_PAIRS):
        transport.send_report(encode_virt_key_events(items[start:start + MAX_PAIRS]))


def _send_report(
    transport: Optional[BridgeTransport],
    report: bytes,
    *,
    label: str,
    dry_run: bool,
    out: Callable[[str], None],
) -> None:
    if dry_run:
        out(f"[dry-run] {label}")
        return
    if transport is None:
        raise KeycodeCommandError("transport Raw HID indisponible")
    transport.send_report(report)


def _set_host_kbd(
    transport: Optional[BridgeTransport],
    enabled: bool,
    *,
    dry_run: bool,
    out: Callable[[str], None],
) -> None:
    _send_report(
        transport,
        encode_set_host_kbd(enabled),
        label=f"SET_HOST_KBD({1 if enabled else 0})",
        dry_run=dry_run,
        out=out,
    )


def _query_status(transport: Optional[BridgeTransport]) -> StatusMessage:
    if transport is None:
        raise KeycodeCommandError("transport Raw HID indisponible")
    transport.send_report(encode_get_status())
    deadline = time.monotonic() + STATUS_TIMEOUT_S
    while time.monotonic() < deadline:
        report = transport.read_report(timeout_ms=50)
        if report is None:
            continue
        try:
            message = decode_in_report(report)
        except ProtocolError:
            continue
        if isinstance(message, StatusMessage):
            return message
    raise KeycodeCommandError("GET_STATUS: aucun STATUS reçu du Clavicore")


def _events_for_positions(positions: Sequence[int], pressed: bool) -> List[KeyEvent]:
    return [KeyEvent(position, pressed) for position in positions]


def _tap(
    transport: Optional[BridgeTransport],
    target: ResolvedTarget,
    *,
    hold_ms: int,
    dry_run: bool,
    sleep_fn: Callable[[float], None],
    out: Callable[[str], None],
) -> None:
    press = _events_for_positions(target.positions, True)
    release = _events_for_positions(target.positions, False)
    sent = False
    try:
        _send_events(transport, press, dry_run=dry_run, out=out)
        sent = True
        sleep_fn(hold_ms / 1000.0)
    finally:
        if sent:
            _send_events(transport, release, dry_run=dry_run, out=out)


# --- Exécution ---------------------------------------------------------------

def execute_send(
    transport: Optional[BridgeTransport],
    keymap: KeymapTable,
    targets: Sequence[str],
    *,
    catalog: AbstractSet[str],
    repeat: int = 1,
    hold_ms: int = 30,
    mode: str = "tap",
    mapper: Optional[KeyMapper] = None,
    dry_run: bool = False,
    sleep_fn: Callable[[float], None] = time.sleep,
    out: Callable[[str], None] = print,
) -> None:
    """Exécute un envoi one-shot (`tap`/`hold`/`release`) ou une commande."""
    tokens = list(targets)
    if not tokens:
        raise KeycodeCommandError("aucune cible")
    if repeat < 1:
        raise KeycodeCommandError(f"--repeat doit être >= 1: {repeat}")
    if hold_ms < 0 or hold_ms > MAX_HOLD_MS:
        raise KeycodeCommandError(f"--hold-ms hors 0..{MAX_HOLD_MS}: {hold_ms}")
    if mode not in ("tap", "hold", "release"):
        raise KeycodeCommandError(f"mode inconnu: {mode}")

    if tokens in (["release-all"], ["release_all"]):
        purged = mapper.release_all() if mapper is not None else []
        if dry_run:
            out(
                "[dry-run] VIRT_RELEASE_ALL"
                + (f" (purge locale {len(purged)} position(s))" if purged else "")
            )
        else:
            _send_report(
                transport,
                encode_virt_release_all(),
                label="VIRT_RELEASE_ALL",
                dry_run=False,
                out=out,
            )
        return

    if tokens[0] == "host_kbd":
        rest = tokens[1:]
        if len(rest) > 1:
            raise KeycodeCommandError("host_kbd attend on|off (ou rien)")
        if rest:
            state = rest[0].lower()
            if state in ("on", "1", "true", "yes"):
                _set_host_kbd(transport, True, dry_run=dry_run, out=out)
            elif state in ("off", "0", "false", "no"):
                _set_host_kbd(transport, False, dry_run=dry_run, out=out)
            else:
                raise KeycodeCommandError(f"host_kbd: état inconnu {rest[0]!r}")
            return

        assigned = bool(
            keymap.positions_for_symbol("host_kbd")
            or keymap.combos_for_symbol("host_kbd")
        )
        if assigned:
            target = resolve_target("host_kbd", keymap, catalog)
            for _ in range(repeat):
                _tap(
                    transport,
                    target,
                    hold_ms=hold_ms,
                    dry_run=dry_run,
                    sleep_fn=sleep_fn,
                    out=out,
                )
            return
        if dry_run:
            out(
                "[dry-run] host_kbd non assigné dans keymap.c : bascule via "
                "GET_STATUS/SET_HOST_KBD (non interrogé en dry-run)"
            )
            return
        status = _query_status(transport)
        _set_host_kbd(transport, not status.host_kbd, dry_run=False, out=out)
        return

    resolved = [resolve_target(token, keymap, catalog) for token in tokens]

    if mode == "hold":
        events: List[KeyEvent] = []
        for target in resolved:
            if mapper is not None:
                events.extend(mapper.hold_positions(target.positions))
            else:
                events.extend(_events_for_positions(target.positions, True))
        _send_events(transport, events, dry_run=dry_run, out=out)
        return

    if mode == "release":
        events = []
        for target in resolved:
            if mapper is not None:
                events.extend(mapper.release_positions(target.positions))
            else:
                events.extend(_events_for_positions(target.positions, False))
        _send_events(transport, events, dry_run=dry_run, out=out)
        return

    if len(resolved) == 1:
        for _ in range(repeat):
            _tap(
                transport,
                resolved[0],
                hold_ms=hold_ms,
                dry_run=dry_run,
                sleep_fn=sleep_fn,
                out=out,
            )
        return

    modifiers = resolved[:-1]
    final = resolved[-1]
    for _ in range(repeat):
        pressed: List[ResolvedTarget] = []
        try:
            for modifier in modifiers:
                _send_events(
                    transport,
                    _events_for_positions(modifier.positions, True),
                    dry_run=dry_run,
                    out=out,
                )
                pressed.append(modifier)
            sleep_fn(min(hold_ms, 20) / 1000.0)
            _tap(
                transport,
                final,
                hold_ms=hold_ms,
                dry_run=dry_run,
                sleep_fn=sleep_fn,
                out=out,
            )
        finally:
            for modifier in reversed(pressed):
                _send_events(
                    transport,
                    _events_for_positions(modifier.positions, False),
                    dry_run=dry_run,
                    out=out,
                )


# --- Console ----------------------------------------------------------------

CONSOLE_HELP = (
    "Commandes: help | status | list/keycodes [all] | release-all | "
    "music on|off | host_kbd [on|off] | hold <cible...> | "
    "release <cible...> | pos <N> [xR] | <cible> [cible2 ...] [xR]"
)


def parse_console_line(line: str) -> ConsoleCommand:
    """Parse une ligne de console interactive de `run`."""
    stripped = line.strip()
    tokens = stripped.split()
    if not tokens:
        return ConsoleCommand("noop")

    if stripped.startswith("-"):
        raise ConsoleOptionError(
            f"{tokens[0]!r} est une option du lanceur (panneau Options), "
            "pas une commande du bridge."
        )

    first = tokens[0].lower()
    rest = tokens[1:]

    if first in ("help", "?"):
        return ConsoleCommand("help")
    if first == "status":
        return ConsoleCommand("status")
    if first in ("list", "keycodes"):
        if rest and rest[0].lower() not in ("all",):
            raise KeycodeCommandError(f"list: argument inconnu {rest[0]!r}")
        return ConsoleCommand("list", tuple(rest))
    if first in ("release-all", "release_all"):
        return ConsoleCommand("release-all")
    if first == "music":
        if len(rest) != 1 or rest[0].lower() not in ("on", "off"):
            raise KeycodeCommandError("music attend on|off")
        return ConsoleCommand("music", (rest[0].lower(),))
    if first == "host_kbd":
        if len(rest) > 1 or (rest and rest[0].lower() not in ("on", "off")):
            raise KeycodeCommandError("host_kbd attend on|off (ou rien)")
        return ConsoleCommand("host_kbd", tuple(arg.lower() for arg in rest))
    if first in ("hold", "release"):
        if not rest:
            raise KeycodeCommandError(f"{first} attend au moins une cible")
        return ConsoleCommand(first, tuple(rest))
    if first == "pos":
        if not rest:
            raise KeycodeCommandError("pos attend une position 1..84")
        repeat = 1
        if len(rest) > 1:
            match = _REPEAT_RE.match(rest[1].lower())
            if match is None:
                raise KeycodeCommandError(f"répétition invalide {rest[1]!r}")
            repeat = int(match.group(1))
        return ConsoleCommand("pos", (rest[0],), repeat)

    repeat = 1
    if rest:
        match = _REPEAT_RE.match(rest[-1].lower())
        if match is not None:
            repeat = int(match.group(1))
            rest = rest[:-1]
    return ConsoleCommand("send", (first, *rest), repeat)


def format_keycodes(
    keymap: KeymapTable,
    catalog: AbstractSet[str],
    *,
    include_unassigned: bool = False,
) -> List[str]:
    """Lignes lisibles des keycodes assignés puis (option) non assignés."""
    assigned = keymap.assigned_symbols()
    combos_by_symbol: dict[str, List[Tuple[int, ...]]] = {}
    for combo in keymap.combos:
        combos_by_symbol.setdefault(combo.binding, []).append(combo.positions)

    lines = ["Keycodes assignés dans keymap.c :"]
    for symbol in sorted(assigned):
        parts = [f"pos {position}" for position in assigned[symbol]]
        for positions in combos_by_symbol.get(symbol, []):
            parts.append("combo " + str(positions))
        lines.append(f"  {symbol:<18} " + ", ".join(parts))

    for symbol in sorted(combos_by_symbol):
        if symbol in assigned:
            continue
        combo_text = " ".join(str(item) for item in combos_by_symbol[symbol])
        lines.append(f"  {symbol:<18} combo {combo_text}")

    if "host_kbd" in catalog and "host_kbd" not in assigned:
        lines.append(f"  {'host_kbd':<18} non assigné (bascule via CLI)")

    combo_symbols = set(combos_by_symbol)
    missing = sorted(
        name
        for name in catalog
        if name not in assigned
        and name not in combo_symbols
        and name != "host_kbd"
        and name != NONE_SYMBOL
    )
    if include_unassigned:
        lines.append("")
        lines.append("Keycodes connus de keycode.h non assignés dans keymap.c :")
        lines.extend(f"  {name}" for name in missing)
    elif missing:
        lines.append("")
        lines.append(
            f"{len(missing)} keycode(s) connu(s) de keycode.h non assigné(s) "
            "(utiliser --all pour la liste)"
        )
    return lines
