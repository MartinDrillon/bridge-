"""CLI `clavicore-bridge` : run / bench / status / monitor / inspect-keymap."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import AbstractSet, Callable, Optional, Sequence

from .geometry import (
    GeometryError,
    GeometryTable,
    default_config_dir,
    default_keymap_path,
)
from .hid_transport import ClavicoreHidTransport, TransportError
from .key_mapper import KeyMapper
from .keycode_commands import KeycodeCommandError, execute_send, format_keycodes
from .keymap_parser import (
    KeymapParseError,
    KeymapTable,
    default_keycode_header_path,
    parse_keycode_catalog,
    parse_keymap,
)
from .protocol import (
    ErrorReason,
    KeyEvent,
    MsgType,
    PhysKeyEventsMessage,
    ProtocolError,
    ProtocolErrorMessage,
    StatusMessage,
    decode_in_report,
    encode_get_status,
    encode_set_host_kbd,
    encode_virt_key_events,
    encode_virt_release_all,
)
from .runtime import RuntimeOptions, build_runtime, describe_key


class BenchError(RuntimeError):
    """Vérification banc ADR-0033 en échec."""


# --- Chargement commun -------------------------------------------------------

def _config_dir(value: Optional[str]) -> Path:
    return Path(value) if value else default_config_dir()


def _keymap_path(value: Optional[str]) -> Path:
    return Path(value) if value else default_keymap_path()


def _load_geometry(config_dir: Path) -> GeometryTable:
    return GeometryTable.load(config_dir / "geometry.yaml")


def _catalog_for(keymap_path: Path) -> set[str]:
    return parse_keycode_catalog(default_keycode_header_path(keymap_path))


def _try_load_keymap(path: Path) -> Optional[KeymapTable]:
    try:
        return parse_keymap(path)
    except KeymapParseError:
        return None


def _message_type(message: object) -> Optional[MsgType]:
    if isinstance(message, PhysKeyEventsMessage):
        return MsgType.PHYS_KEY_EVENTS
    if isinstance(message, StatusMessage):
        return MsgType.STATUS
    if isinstance(message, ProtocolErrorMessage):
        return MsgType.PROTOCOL_ERROR
    return None


def _recv_until(
    transport,
    allowed: AbstractSet[MsgType],
    timeout_s: float,
    *,
    forbid: AbstractSet[MsgType] = frozenset(),
):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        report = transport.read_report(timeout_ms=50)
        if report is None:
            continue
        message = decode_in_report(report)
        msg_type = _message_type(message)
        if msg_type is None:
            continue
        if msg_type in forbid:
            raise BenchError(f"trame IN inattendue: {msg_type.name}")
        if msg_type in allowed:
            return message
    names = ", ".join(sorted(t.name for t in allowed))
    raise BenchError(f"délai dépassé en attendant: {names}")


def _request_status(
    transport,
    timeout_s: float,
    *,
    forbid: AbstractSet[MsgType] = frozenset(),
) -> StatusMessage:
    transport.send_report(encode_get_status())
    return _recv_until(transport, {MsgType.STATUS}, timeout_s, forbid=forbid)


def _request_status_expected(
    transport, expected_host_kbd: bool, timeout_s: float
) -> StatusMessage:
    """Attend un STATUS dont `host_kbd` vaut la valeur attendue.

    Le Clavicore émet un STATUS spontané à chaque transition `host_kbd`
    (ADR-0033) : un STATUS résiduel encore en file ne doit jamais faire
    échouer la vérification. On ignore les STATUS non conformes et on renvoie
    GET_STATUS une seconde fois si besoin.
    """
    for _ in range(2):
        transport.send_report(encode_get_status())
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            report = transport.read_report(timeout_ms=50)
            if report is None:
                continue
            message = decode_in_report(report)
            if isinstance(message, StatusMessage) and message.host_kbd == expected_host_kbd:
                return message
    raise BenchError(
        f"délai dépassé en attendant STATUS host_kbd={expected_host_kbd}"
    )


# --- bench -------------------------------------------------------------------

def run_bench(
    transport,
    *,
    pos: int = 40,
    non_interactive: bool = False,
    keymap: Optional[KeymapTable] = None,
    geometry: Optional[GeometryTable] = None,
    timeout: float = 2.0,
    out: Callable[[str], None] = print,
) -> None:
    """Déroule les 5 vérifications banc ADR-0033.

    `VIRT_RELEASE_ALL` et `SET_HOST_KBD(0)` sont toujours envoyés en `finally`,
    même en cas d'erreur ou d'interruption.
    """
    if not 1 <= pos <= 84:
        raise BenchError(f"--pos hors 1..84: {pos}")

    try:
        # 1. Connexion + GET_STATUS.
        status = _request_status(transport, timeout)
        out(
            f"[1/5] GET_STATUS: keymap={status.keymap_pos_count} "
            f"flags=0x{status.flags:02X} virt={status.virt_held} phys={status.phys_held}"
        )
        if status.keymap_pos_count != 84:
            raise BenchError(
                f"keymap_pos_count={status.keymap_pos_count} (attendu 84)"
            )

        # 2. VIRT_KEY_EVENTS press/release + STATUS + absence d'écho PHYS.
        transport.send_report(encode_virt_key_events([KeyEvent(pos, True)]))
        status = _request_status(transport, timeout, forbid={MsgType.PHYS_KEY_EVENTS})
        out(f"[2/5] appui virtuel pos {pos}: virt_held={status.virt_held}")
        if status.virt_held < 1:
            raise BenchError(f"virt_held={status.virt_held} après appui virtuel")

        transport.send_report(encode_virt_key_events([KeyEvent(pos, False)]))
        status = _request_status(transport, timeout, forbid={MsgType.PHYS_KEY_EVENTS})
        out(f"[2/5] relâche virtuel pos {pos}: virt_held={status.virt_held}")
        if status.virt_held != 0:
            raise BenchError(f"virt_held={status.virt_held} après relâche virtuel")

        # 3. VIRT_RELEASE_ALL après maintien.
        transport.send_report(encode_virt_key_events([KeyEvent(pos, True)]))
        transport.send_report(encode_virt_release_all())
        status = _request_status(transport, timeout)
        out(f"[3/5] VIRT_RELEASE_ALL: virt_held={status.virt_held}")
        if status.virt_held != 0:
            raise BenchError(f"virt_held={status.virt_held} après VIRT_RELEASE_ALL")

        if not non_interactive:
            out("[3/5] optionnel: test phys||virt (Entrée pour continuer)")
            transport.send_report(encode_virt_key_events([KeyEvent(pos, True)]))
            try:
                input("Maintenez la position virtuelle tenue, appuyez/relâchez une touche physique, puis Entrée...")
            finally:
                transport.send_report(encode_virt_release_all())

        # 4. Réception PHYS_KEY_EVENTS.
        if non_interactive:
            out("[4/5] réception 0x81 PHYS_KEY_EVENTS sautée (--non-interactive)")
        else:
            out("[4/5] appuyez puis relâchez une touche physique du Clavicore...")
            message = _recv_until(
                transport, {MsgType.PHYS_KEY_EVENTS}, max(timeout, 15.0)
            )
            for event in message.events:
                state = "appui" if event.pressed else "relâche"
                if geometry is not None and keymap is not None:
                    out(f"[4/5] {state} {describe_key(geometry, keymap, event.position)}")
                else:
                    out(f"[4/5] {state} pos {event.position}")

        # 5. HOST_KBD + refus VIRT + mauvaise version.
        transport.send_report(encode_set_host_kbd(True))
        status = _request_status_expected(transport, True, timeout)
        out(f"[5/5] SET_HOST_KBD(1): host_kbd={status.host_kbd}")
        if not status.host_kbd:
            raise BenchError("host_kbd=0 après SET_HOST_KBD(1)")

        transport.send_report(encode_virt_key_events([KeyEvent(pos, True)]))
        error = _recv_until(transport, {MsgType.PROTOCOL_ERROR}, timeout)
        out(f"[5/5] VIRT refusé: type=0x{error.rejected_type:02X} reason={error.reason}")
        if error.rejected_type != MsgType.VIRT_KEY_EVENTS or error.reason != ErrorReason.REJECTED_IN_MODE:
            raise BenchError(
                f"attendu rejected_type=0x01 reason=5, reçu "
                f"0x{error.rejected_type:02X}/{error.reason}"
            )

        bad_version = bytearray(64)
        bad_version[0] = 0x02
        bad_version[1] = int(MsgType.VIRT_RELEASE_ALL)
        bad_version[2] = 0
        transport.send_report(bytes(bad_version))
        error = _recv_until(transport, {MsgType.PROTOCOL_ERROR}, timeout)
        out(f"[5/5] mauvaise version: reason={error.reason}")
        if error.reason != ErrorReason.BAD_VERSION:
            raise BenchError(
                f"attendu BAD_VERSION (1), reçu reason={error.reason}"
            )

        transport.send_report(encode_set_host_kbd(False))
        status = _request_status_expected(transport, False, timeout)
        out(f"[5/5] SET_HOST_KBD(0): host_kbd={status.host_kbd}")
        if status.host_kbd:
            raise BenchError("host_kbd=1 après SET_HOST_KBD(0)")
    finally:
        for report in (encode_virt_release_all(), encode_set_host_kbd(False)):
            try:
                transport.send_report(report)
            except Exception:
                pass


# --- Commandes ---------------------------------------------------------------

def cmd_run(args: argparse.Namespace) -> int:
    config_dir = _config_dir(args.config_dir)
    geometry = _load_geometry(config_dir)
    keymap_path = _keymap_path(args.keymap)
    keymap = parse_keymap(keymap_path)
    runtime = build_runtime(
        geometry=geometry,
        mapper=KeyMapper(geometry),
        keymap=keymap,
        options=RuntimeOptions(
            start_active=args.start_active,
            dry_run=args.dry_run,
            verbose=args.verbose,
            enable_console=not args.no_console,
        ),
        catalog=_catalog_for(keymap_path),
    )
    runtime.run()
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    geometry = _load_geometry(_config_dir(args.config_dir))
    keymap = _try_load_keymap(_keymap_path(args.keymap))
    transport = ClavicoreHidTransport()
    transport.open()
    try:
        run_bench(
            transport,
            pos=args.pos,
            non_interactive=args.non_interactive,
            keymap=keymap,
            geometry=geometry,
            timeout=args.timeout,
        )
    finally:
        try:
            transport.close()
        except Exception:
            pass
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    transport = ClavicoreHidTransport()
    transport.open()
    try:
        status = _request_status(transport, 2.0)
        print(
            f"STATUS flags=0x{status.flags:02X} "
            f"host_kbd={status.host_kbd} maintenance={status.maintenance} "
            f"local_solenoids={status.local_solenoids} usb_midi_out={status.usb_midi_out} "
            f"keymap={status.keymap_pos_count} virt={status.virt_held} phys={status.phys_held}"
        )
    finally:
        # `status` est en lecture seule : n'envoie que GET_STATUS.
        transport.close(release_on_close=False)
    return 0


def cmd_monitor(args: argparse.Namespace) -> int:
    config_dir = _config_dir(args.config_dir)
    geometry = _load_geometry(config_dir)
    keymap = parse_keymap(_keymap_path(args.keymap))
    transport = ClavicoreHidTransport()
    transport.open()
    print("Monitor actif (Ctrl+C pour quitter)")
    try:
        while True:
            report = transport.read_report(timeout_ms=200)
            if report is None:
                continue
            message = decode_in_report(report)
            if isinstance(message, PhysKeyEventsMessage):
                for event in message.events:
                    state = "appui" if event.pressed else "relâche"
                    print(f"{state:8s} {describe_key(geometry, keymap, event.position)}")
            elif isinstance(message, StatusMessage):
                print(
                    f"STATUS flags=0x{message.flags:02X} keymap={message.keymap_pos_count} "
                    f"virt={message.virt_held} phys={message.phys_held}"
                )
            elif isinstance(message, ProtocolErrorMessage):
                print(
                    f"PROTOCOL_ERROR rejected_type=0x{message.rejected_type:02X} "
                    f"reason={message.reason}"
                )
    except KeyboardInterrupt:
        print("Monitor arrêté")
    finally:
        transport.close()
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    keymap_path = _keymap_path(args.keymap)
    keymap = parse_keymap(keymap_path)
    catalog = _catalog_for(keymap_path)
    mode = "hold" if args.hold else "release" if args.release else "tap"

    transport = None
    if not args.dry_run:
        transport = ClavicoreHidTransport()
        transport.open()
    try:
        execute_send(
            transport,
            keymap,
            args.targets,
            catalog=catalog,
            repeat=args.repeat,
            hold_ms=args.hold_ms,
            mode=mode,
            dry_run=args.dry_run,
        )
    finally:
        if transport is not None:
            try:
                transport.close(release_on_close=not args.hold)
            except Exception:
                pass
    return 0


def cmd_keycodes(args: argparse.Namespace) -> int:
    keymap_path = _keymap_path(args.keymap)
    keymap = parse_keymap(keymap_path)
    catalog = _catalog_for(keymap_path)
    for line in format_keycodes(
        keymap, catalog, include_unassigned=args.all
    ):
        print(line)
    return 0


def cmd_inspect_keymap(args: argparse.Namespace) -> int:
    config_dir = _config_dir(args.config_dir)
    geometry = _load_geometry(config_dir)
    keymap = parse_keymap(_keymap_path(args.keymap))

    print("Couche base (iteMX2 -> Clavicore)")
    for key in geometry.keys:
        if key.role == "toggle_music_layer":
            symbol = "(bascule musique)"
        else:
            symbol = keymap.symbol(key.clavicore_pos)
        print(
            f"  itemx {key.itemx_pos:2d} -> clav {key.clavicore_pos:2d}  "
            f"{symbol:<18} {key.bepo_label}"
        )

    print("\nPositions Clavicore hors iteMX2 (accessibles par CLI) :")
    played = {
        key.clavicore_pos for key in geometry.keys if key.role != "toggle_music_layer"
    }
    outside = [
        pos for pos in range(1, 85) if pos not in played and keymap.symbol(pos) != "none"
    ]
    for position in outside:
        print(
            f"  clav {position:2d}  {keymap.symbol(position):<14} "
            f"(send pos:{position})"
        )
    return 0


# --- Parser ----------------------------------------------------------------

def _positive_int(value: str) -> int:
    result = int(value)
    if result < 1:
        raise argparse.ArgumentTypeError(f"valeur >= 1 attendue: {value}")
    return result


def _non_negative_int(value: str) -> int:
    result = int(value)
    if result < 0:
        raise argparse.ArgumentTypeError(f"valeur >= 0 attendue: {value}")
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clavicore-bridge",
        description="Compagnon PC Clavicore / iteMX2 (ADR-0033)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="boucle temps réel iteMX2 -> Clavicore")
    run.add_argument("--config-dir", default=None)
    run.add_argument("--keymap", default=None)
    run.add_argument("--start-active", action="store_true")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument(
        "--verbose",
        action="store_true",
        help="journal détaillé préfixé [verbose] (clavier, mode, rapports)",
    )
    run.add_argument(
        "--no-console",
        action="store_true",
        help="désactive la console interactive intégrée",
    )
    run.set_defaults(func=cmd_run)

    bench = sub.add_parser("bench", help="vérifications banc ADR-0033")
    bench.add_argument("--pos", type=int, default=40)
    bench.add_argument("--non-interactive", action="store_true")
    bench.add_argument("--keymap", default=None)
    bench.add_argument("--config-dir", default=None)
    bench.add_argument("--timeout", type=float, default=2.0)
    bench.set_defaults(func=cmd_bench)

    status = sub.add_parser("status", help="résumé GET_STATUS")
    status.set_defaults(func=cmd_status)

    monitor = sub.add_parser("monitor", help="écoute PHYS_KEY_EVENTS / STATUS")
    monitor.add_argument("--keymap", default=None)
    monitor.add_argument("--config-dir", default=None)
    monitor.set_defaults(func=cmd_monitor)

    send = sub.add_parser(
        "send", help="envoie des keycodes/positions au Clavicore (one-shot)"
    )
    send.add_argument(
        "targets",
        nargs="+",
        help="keycode, combo, note naturelle, pos:N, release-all ou host_kbd",
    )
    send.add_argument("--repeat", type=_positive_int, default=1)
    exclusive = send.add_mutually_exclusive_group()
    exclusive.add_argument(
        "--hold", action="store_true", help="maintient sans relâcher"
    )
    exclusive.add_argument(
        "--release", action="store_true", help="relâche les positions"
    )
    send.add_argument("--hold-ms", type=_non_negative_int, default=30)
    send.add_argument("--keymap", default=None)
    send.add_argument("--dry-run", action="store_true")
    send.set_defaults(func=cmd_send)

    keycodes = sub.add_parser(
        "keycodes", help="keycodes assignés dans keymap.c (et connus de keycode.h)"
    )
    keycodes.add_argument("--keymap", default=None)
    keycodes.add_argument(
        "--all",
        action="store_true",
        help="liste aussi les keycodes de keycode.h non assignés",
    )
    keycodes.set_defaults(func=cmd_keycodes)

    inspect_cmd = sub.add_parser(
        "inspect-keymap", help="table iteMX2 + positions Clavicore hors iteMX2"
    )
    inspect_cmd.add_argument("--keymap", default=None)
    inspect_cmd.add_argument("--config-dir", default=None)
    inspect_cmd.set_defaults(func=cmd_inspect_keymap)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (
        GeometryError,
        KeymapParseError,
        KeycodeCommandError,
        TransportError,
        BenchError,
    ) as exc:
        print(f"erreur: {exc}", file=sys.stderr)
        return 2
    except ProtocolError as exc:
        print(f"protocole: {exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("interrompu", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
