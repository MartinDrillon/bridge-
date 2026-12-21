"""Logique pure et système du lanceur graphique Linux « Clavicore ».

Le module ne dépend que de la bibliothèque standard (pas de Tkinter) : il gère
la configuration utilisateur, la détection du port série CDC Clavicore
(VID ``0xCAFE`` / PID ``0x4012``), la session PuTTY dédiée (écho local et
édition de ligne forcés, ADR-0015), les commandes de lancement/arrêt des trois
entités (UVI Workstation, bridge, console PuTTY) et l'état exposé à l'interface.
"""

from __future__ import annotations

import codecs
import json
import os
import pty
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import tty
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import BinaryIO, Protocol

SESSION_NAME = "Clavicore"
UVI_WINDOWS_EXE = r"C:\Program Files\UVI Player\UVI Player.exe"
UVI_PROCESS_PATTERN = "UVI Player.exe"
BRIDGE_PROCESS_PATTERN = "clavicore_bridge run"
CLAVICORE_VID = "cafe"
CLAVICORE_PID = "4012"
PUTTY_SERCFG = "115200,8,n,1,N"
# Énumération PuTTY confirmée : FORCE_ON=0, FORCE_OFF=1, AUTO=2.
# L'ancienne valeur 2 (« Auto ») n'activait pas l'écho local voulu (ADR-0015).
PUTTY_FORCE_ON = "0"
UVI_CLEANUP_DELAY_S = 1.0
STOP_TIMEOUT_S = 3.0
BRIDGE_OUTPUT_HISTORY = 5000


class LauncherError(RuntimeError):
    """Erreur explicite du lanceur (message affichable dans la ligne)."""


class EntityUnavailable(LauncherError):
    """Prérequis absent (port, binaire) : l'entité reste « en attente »."""


class Entity(str, Enum):
    UVI = "uvi"
    BRIDGE = "bridge"
    CONSOLE = "console"


ENTITY_LABELS: Mapping[Entity, str] = {
    Entity.UVI: "UVI Workstation",
    Entity.BRIDGE: "Bridge",
    Entity.CONSOLE: "Console Clavicore (PuTTY)",
}

START_ORDER: tuple[Entity, ...] = (Entity.UVI, Entity.BRIDGE, Entity.CONSOLE)
STOP_ORDER: tuple[Entity, ...] = (Entity.CONSOLE, Entity.BRIDGE, Entity.UVI)


class EntityState(str, Enum):
    STOPPED = "stopped"
    PENDING = "pending"
    ACTIVE = "active"
    WAITING = "waiting"


STATE_LABELS_FR: Mapping[EntityState, str] = {
    EntityState.STOPPED: "arrêté",
    EntityState.PENDING: "en attente",
    EntityState.ACTIVE: "actif",
    EntityState.WAITING: "en attente",
}


# --- Configuration utilisateur ----------------------------------------------


@dataclass(frozen=True)
class LauncherOptions:
    verbose: bool = False
    no_console: bool = False
    dry_run: bool = False

    def to_dict(self) -> dict[str, bool]:
        return {
            "verbose": self.verbose,
            "no_console": self.no_console,
            "dry_run": self.dry_run,
        }

    @classmethod
    def from_dict(cls, data: object) -> LauncherOptions:
        if not isinstance(data, dict):
            return cls()

        def as_bool(key: str) -> bool:
            value = data.get(key, False)
            return value if isinstance(value, bool) else False

        return cls(
            verbose=as_bool("verbose"),
            no_console=as_bool("no_console"),
            dry_run=as_bool("dry_run"),
        )


def default_config_dir(
    env: Mapping[str, str] | None = None, home: Path | None = None
) -> Path:
    environment = os.environ if env is None else env
    user_home = Path(home) if home is not None else Path(environment.get("HOME") or Path.home())
    xdg = environment.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else user_home / ".config"
    return base / "clavicore"


def default_config_path(
    env: Mapping[str, str] | None = None, home: Path | None = None
) -> Path:
    return default_config_dir(env, home) / "launcher.json"


def default_state_dir(
    env: Mapping[str, str] | None = None, home: Path | None = None
) -> Path:
    environment = os.environ if env is None else env
    user_home = Path(home) if home is not None else Path(environment.get("HOME") or Path.home())
    xdg = environment.get("XDG_STATE_HOME")
    base = Path(xdg).expanduser() if xdg else user_home / ".local" / "state"
    return base / "clavicore"


def default_bridge_log_path(
    env: Mapping[str, str] | None = None, home: Path | None = None
) -> Path:
    return default_state_dir(env, home) / "bridge.log"


def load_options(path: Path) -> LauncherOptions:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return LauncherOptions()
    return LauncherOptions.from_dict(raw)


def save_options(path: Path, options: LauncherOptions) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(options.to_dict(), indent=2, sort_keys=True) + "\n"
    temporary.write_text(payload, encoding="utf-8")
    os.replace(temporary, path)


# --- Commandes générées ------------------------------------------------------


def bridge_option_flags(options: LauncherOptions) -> list[str]:
    flags: list[str] = []
    if options.verbose:
        flags.append("--verbose")
    if options.no_console:
        flags.append("--no-console")
    if options.dry_run:
        flags.append("--dry-run")
    return flags


def build_bridge_command(python: str, options: LauncherOptions) -> list[str]:
    return [python, "-m", "clavicore_bridge", "run", *bridge_option_flags(options)]


def build_bridge_env(base_env: Mapping[str, str], src_dir: Path) -> dict[str, str]:
    env = dict(base_env)
    existing = env.get("PYTHONPATH")
    src = str(src_dir)
    env["PYTHONPATH"] = f"{src}{os.pathsep}{existing}" if existing else src
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


def build_uvi_cleanup_commands(
    wineserver: str, pkill: str = "pkill"
) -> list[list[str]]:
    return [
        [wineserver, "-k"],
        [pkill, "-9", "-f", "UVI|iLok|wineserver"],
    ]


def build_uvi_launch_command(wine: str) -> list[str]:
    return [wine, UVI_WINDOWS_EXE]


def build_uvi_launch_env(base_env: Mapping[str, str]) -> dict[str, str]:
    env = dict(base_env)
    env["WINEDEBUG"] = "-all"
    return env


def build_putty_command(
    putty: str, serial_port: str, session_name: str = SESSION_NAME
) -> list[str]:
    return [
        putty,
        "-load",
        session_name,
        "-serial",
        serial_port,
        "-sercfg",
        PUTTY_SERCFG,
    ]


def build_pgrep_command(pattern: str) -> list[str]:
    return ["pgrep", "-f", pattern]


# --- Session PuTTY -----------------------------------------------------------


def putty_session_path(home: Path, session_name: str = SESSION_NAME) -> Path:
    return home / ".putty" / "sessions" / session_name


def ensure_putty_session(
    home: Path,
    *,
    serial_line: str | None = None,
    session_name: str = SESSION_NAME,
) -> Path:
    """Crée/met à jour la session PuTTY « Clavicore » (écho + édition forcés).

    PuTTY encode ``LocalEcho`` / ``LocalEdit`` avec ``FORCE_ON=0``,
    ``FORCE_OFF=1`` et ``AUTO=2`` (ADR-0015) : on écrit donc ``0`` pour
    forcer l'écho local et l'édition de ligne.
    """
    path = putty_session_path(home, session_name)
    values: dict[str, str] = {}
    if path.is_file():
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line or line.lstrip().startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                if key:
                    values[key] = value.strip()
        except OSError:
            values = {}
    values.update(
        {
            "Protocol": "serial",
            "SerialSpeed": "115200",
            "SerialDataBits": "8",
            "SerialStopHalfbits": "2",
            "SerialParity": "0",
            "SerialFlowControl": "0",
            # 0 = « Force on » (1 Force off, 2 Auto) : ADR-0015.
            "LocalEcho": PUTTY_FORCE_ON,
            "LocalEdit": PUTTY_FORCE_ON,
        }
    )
    if serial_line:
        values["SerialLine"] = serial_line
    elif "SerialLine" not in values:
        values["SerialLine"] = "/dev/ttyACM0"
    path.parent.mkdir(parents=True, exist_ok=True)
    content = "".join(f"{key}={values[key]}\n" for key in sorted(values))
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    os.replace(temporary, path)
    return path


# --- Détection du port série Clavicore (sysfs) -------------------------------


def _normalize_hex_id(value: str) -> str:
    text = value.strip().lower()
    text = text.removeprefix("0x")
    return text.zfill(4)


def _read_usb_identity(directory: Path) -> tuple[str, str] | None:
    id_vendor = directory / "idVendor"
    id_product = directory / "idProduct"
    try:
        if id_vendor.is_file() and id_product.is_file():
            return (
                _normalize_hex_id(id_vendor.read_text(encoding="utf-8")),
                _normalize_hex_id(id_product.read_text(encoding="utf-8")),
            )
    except OSError:
        pass
    uevent = directory / "uevent"
    try:
        text = uevent.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        if not line.startswith("PRODUCT="):
            continue
        parts = line.split("=", 1)[1].strip().split("/")
        if len(parts) >= 2:
            return (_normalize_hex_id(parts[0]), _normalize_hex_id(parts[1]))
    return None


def _tty_usb_identity(tty_entry: Path) -> tuple[str, str] | None:
    device = tty_entry / "device"
    try:
        resolved = device.resolve(strict=True)
    except OSError:
        return None
    for ancestor in (resolved, *resolved.parents):
        identity = _read_usb_identity(ancestor)
        if identity is not None:
            return identity
    return None


def find_clavicore_serial_port(
    sysfs_root: Path = Path("/sys"),
    dev_root: Path = Path("/dev"),
    *,
    vid: str = CLAVICORE_VID,
    pid: str = CLAVICORE_PID,
) -> str | None:
    """Retourne le ttyACM du Clavicore (VID/PID USB), sinon by-id Clavicore."""
    expected = (_normalize_hex_id(vid), _normalize_hex_id(pid))
    tty_root = sysfs_root / "class" / "tty"
    try:
        entries = sorted(tty_root.glob("ttyACM*"))
    except OSError:
        entries = []
    for entry in entries:
        if _tty_usb_identity(entry) != expected:
            continue
        dev_path = dev_root / entry.name
        try:
            if dev_path.exists():
                return str(dev_path)
        except OSError:
            continue
    by_id = dev_root / "serial" / "by-id"
    try:
        candidates = sorted(by_id.iterdir())
    except OSError:
        candidates = []
    for candidate in candidates:
        if "clavicore" not in candidate.name.lower():
            continue
        try:
            if candidate.exists():
                return str(candidate)
        except OSError:
            continue
    return None


# --- Détection de processus --------------------------------------------------


def pid_matches_putty_cmdline(
    args: Sequence[str],
    *,
    session_name: str = SESSION_NAME,
    serial_port: str | None = None,
) -> bool:
    if not args:
        return False
    if Path(args[0]).name != "putty":
        return False
    if any(session_name in argument for argument in args):
        return True
    if "-serial" in args:
        return True
    return bool(serial_port and serial_port in args)


def _pid_alive(pid: int) -> bool:
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        closing = stat_text.rfind(")")
        if closing + 2 < len(stat_text) and stat_text[closing + 2] == "Z":
            return False
    except OSError:
        pass
    return True


def _safe_signal(pid: int, sig: int) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


class BridgeProcess:
    """Processus bridge piloté via un pseudo-terminal (console interactive).

    Le PTY rend ``sys.stdin.isatty()`` vrai côté bridge : la console interactive
    interne (``help``, ``status``, ``music on/off``...) reste donc active même
    quand le lanceur graphique redirige la sortie. Chaque octet écrit par le
    bridge est recopié dans ``bridge.log`` et découpé en lignes pour l'interface.
    """

    def __init__(
        self,
        popen: subprocess.Popen[bytes],
        master_fd: int,
        log_file: BinaryIO,
    ) -> None:
        self.popen = popen
        self._master_fd: int | None = master_fd
        self._log_file: BinaryIO = log_file
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._output: deque[str] = deque(maxlen=BRIDGE_OUTPUT_HISTORY)
        self._closing = False
        self._reader = threading.Thread(
            target=self._reader_loop, name="BridgePtyReader", daemon=True
        )
        self._reader.start()

    @classmethod
    def start(
        cls,
        command: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        log_path: Path,
        header: bytes = b"",
    ) -> BridgeProcess:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        master_fd, slave_fd = pty.openpty()
        try:
            tty.setraw(slave_fd)
        except OSError:
            pass
        log_file = open(log_path, "ab")  # noqa: SIM115 - gardé ouvert par le lecteur PTY
        try:
            if header:
                log_file.write(header)
                log_file.flush()
            popen = subprocess.Popen(
                list(command),
                cwd=str(cwd),
                env=dict(env),
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
        except BaseException:
            os.close(master_fd)
            os.close(slave_fd)
            log_file.close()
            raise
        os.close(slave_fd)
        return cls(popen, master_fd, log_file)

    def _append_line(self, line: str) -> None:
        with self._lock:
            self._output.append(line)

    def _reader_loop(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        text_buffer = ""
        while True:
            fd = self._master_fd
            if fd is None:
                break
            try:
                chunk = os.read(fd, 4096)
            except InterruptedError:
                continue
            except OSError:
                break
            if not chunk:
                break
            with self._lock:
                try:
                    self._log_file.write(chunk)
                    self._log_file.flush()
                except (OSError, ValueError):
                    pass
            text_buffer += decoder.decode(chunk)
            while "\n" in text_buffer:
                line, text_buffer = text_buffer.split("\n", 1)
                self._append_line(line.rstrip("\r"))
        tail = decoder.decode(b"", final=True) + text_buffer
        if tail:
            for line in tail.splitlines():
                self._append_line(line.rstrip("\r"))

    def send_command(self, line: str) -> bool:
        """Écrit une ligne sur l'entrée du bridge (console interactive)."""
        if self._closing or self.popen.poll() is not None:
            return False
        fd = self._master_fd
        if fd is None:
            return False
        payload = (line.rstrip("\r\n") + "\n").encode("utf-8")
        try:
            with self._write_lock:
                view = memoryview(payload)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        return False
                    view = view[written:]
            return True
        except OSError:
            return False

    def drain_output(self) -> list[str]:
        """Retourne et vide les lignes reçues du bridge depuis le dernier appel."""
        with self._lock:
            lines = list(self._output)
            self._output.clear()
        return lines

    def close(self, timeout: float = 1.0) -> None:
        """Ferme le PTY et le journal après arrêt du processus bridge."""
        self._closing = True
        reader = self._reader
        if reader.is_alive():
            reader.join(timeout)
        with self._lock:
            fd = self._master_fd
            self._master_fd = None
            log_file = self._log_file
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            log_file.close()
        except OSError:
            pass


# --- Backend réel -------------------------------------------------------------


class LauncherBackend(Protocol):
    def is_active(self, entity: Entity) -> bool: ...

    def unavailable_reason(self, entity: Entity) -> str | None: ...

    def active_detail(self, entity: Entity) -> str: ...

    def start(self, entity: Entity, options: LauncherOptions) -> None: ...

    def stop(self, entity: Entity) -> None: ...


class SystemBackend:
    """Backend Linux réel (processus, PuTTY, Wine, sysfs)."""

    def __init__(
        self,
        *,
        bridge_dir: Path | None = None,
        env: Mapping[str, str] | None = None,
        home: Path | None = None,
        state_dir: Path | None = None,
        stop_timeout_s: float = STOP_TIMEOUT_S,
        cleanup_delay_s: float = UVI_CLEANUP_DELAY_S,
    ) -> None:
        self._env = dict(os.environ if env is None else env)
        default_home = self._env.get("HOME")
        self._home = Path(home) if home is not None else (
            Path(default_home) if default_home else Path.home()
        )
        if bridge_dir is None:
            self._bridge_dir = Path(__file__).resolve().parents[2]
        else:
            self._bridge_dir = Path(bridge_dir).resolve()
        self._state_dir = (
            Path(state_dir) if state_dir is not None else default_state_dir(self._env, self._home)
        )
        self._log_path = self._state_dir / "bridge.log"
        self._stop_timeout_s = stop_timeout_s
        self._cleanup_delay_s = cleanup_delay_s
        self._lock = threading.RLock()
        self._uvi_popen: subprocess.Popen[bytes] | None = None
        self._bridge_popen: subprocess.Popen[bytes] | None = None
        self._bridge_process: BridgeProcess | None = None
        self._putty_popen: subprocess.Popen[bytes] | None = None
        self._console_port_hint: str | None = None
        self._resolved_bridge_python: str | None = None

    # -- outils système -----------------------------------------------------

    def _which(self, name: str, extra: Sequence[str] = ()) -> str | None:
        found = shutil.which(name, path=self._env.get("PATH"))
        if found:
            return found
        for candidate in extra:
            path = Path(candidate)
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
        return None

    def _pgrep(self, pattern: str) -> list[int]:
        try:
            result = subprocess.run(
                build_pgrep_command(pattern),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        pids: list[int] = []
        for line in result.stdout.splitlines():
            text = line.strip()
            if not text.isdigit():
                continue
            pid = int(text)
            if pid != os.getpid():
                pids.append(pid)
        return pids

    def _proc_putty_pids(self) -> list[int]:
        pids: list[int] = []
        proc = Path("/proc")
        try:
            entries = list(proc.iterdir())
        except OSError:
            return []
        for entry in entries:
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid == os.getpid():
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
            except OSError:
                continue
            args = [
                part.decode("utf-8", errors="replace")
                for part in raw.split(b"\x00")
                if part
            ]
            if pid_matches_putty_cmdline(args):
                pids.append(pid)
        return sorted(pids)

    def _resolve_uv_tools(self) -> tuple[str | None, str | None, str | None]:
        wine = self._which("wine", ("/opt/wine-staging/bin/wine", "/usr/bin/wine"))
        wineserver: str | None = None
        if wine:
            sibling = Path(wine).with_name("wineserver")
            if sibling.is_file() and os.access(sibling, os.X_OK):
                wineserver = str(sibling)
        if wineserver is None:
            wineserver = self._which(
                "wineserver",
                ("/opt/wine-staging/bin/wineserver", "/usr/bin/wineserver"),
            )
        pkill = self._which("pkill", ("/usr/bin/pkill", "/bin/pkill"))
        return wine, wineserver, pkill

    def _python_has_bridge_modules(self, python: str) -> bool:
        try:
            result = subprocess.run(
                [python, "-c", "import yaml, hid"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0

    def resolve_bridge_python(self) -> str:
        if self._resolved_bridge_python is not None:
            return self._resolved_bridge_python
        override = self._env.get("CLAVICORE_BRIDGE_PYTHON")
        if override:
            self._resolved_bridge_python = override
            return override
        candidates = [
            sys.executable,
            str(self._bridge_dir.parent / ".venv" / "bin" / "python"),
            str(self._bridge_dir / ".venv" / "bin" / "python"),
            shutil.which("python3") or "python3",
        ]
        seen: set[str] = set()
        for candidate in candidates:
            if candidate in seen or not candidate:
                continue
            seen.add(candidate)
            if "/" in candidate and not Path(candidate).is_file():
                continue
            if self._python_has_bridge_modules(candidate):
                self._resolved_bridge_python = candidate
                return candidate
        self._resolved_bridge_python = sys.executable
        return sys.executable

    def _putty_path(self) -> str | None:
        return self._which("putty", ("/usr/bin/putty",))

    # -- état ---------------------------------------------------------------

    def is_active(self, entity: Entity) -> bool:
        if entity is Entity.UVI:
            with self._lock:
                popen = self._uvi_popen
            if popen is not None and popen.poll() is None:
                return True
            return bool(self._pgrep(UVI_PROCESS_PATTERN))
        if entity is Entity.BRIDGE:
            with self._lock:
                popen = self._bridge_popen
            if popen is not None and popen.poll() is None:
                return True
            return bool(self._pgrep(BRIDGE_PROCESS_PATTERN))
        with self._lock:
            popen = self._putty_popen
        if popen is not None and popen.poll() is None:
            return True
        return bool(self._proc_putty_pids())

    def unavailable_reason(self, entity: Entity) -> str | None:
        if entity is Entity.UVI:
            wine, wineserver, pkill = self._resolve_uv_tools()
            if wine is None:
                return "wine introuvable"
            if wineserver is None:
                return "wineserver introuvable"
            if pkill is None:
                return "pkill introuvable"
            return None
        if entity is Entity.BRIDGE:
            if not (self._bridge_dir / "src" / "clavicore_bridge").is_dir():
                return "module bridge introuvable"
            return None
        putty = self._putty_path()
        if putty is None:
            return "PuTTY introuvable"
        port = find_clavicore_serial_port()
        if port is None:
            return "Clavicore non branché"
        return None

    def active_detail(self, entity: Entity) -> str:
        if entity is Entity.BRIDGE:
            return f"journal : {self._log_path}"
        if entity is Entity.CONSOLE:
            with self._lock:
                port = self._console_port_hint
            if port is None:
                port = find_clavicore_serial_port()
            return f"port : {port}" if port else "session PuTTY"
        return ""

    # -- démarrage / arrêt --------------------------------------------------

    def start(self, entity: Entity, options: LauncherOptions) -> None:
        if entity is Entity.UVI:
            self._start_uvi()
        elif entity is Entity.BRIDGE:
            self._start_bridge(options)
        else:
            self._start_console()

    def stop(self, entity: Entity) -> None:
        if entity is Entity.UVI:
            self._stop_uvi()
        elif entity is Entity.BRIDGE:
            self._stop_bridge()
        else:
            self._stop_console()

    def _run_quiet(self, argv: Sequence[str], timeout: float = 5.0) -> None:
        try:
            subprocess.run(
                list(argv),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass

    def _require_uv_tools(self) -> tuple[str, str, str]:
        wine, wineserver, pkill = self._resolve_uv_tools()
        if wine is None:
            raise EntityUnavailable("wine introuvable")
        if wineserver is None:
            raise EntityUnavailable("wineserver introuvable")
        if pkill is None:
            raise EntityUnavailable("pkill introuvable")
        return wine, wineserver, pkill

    def _start_uvi(self) -> None:
        wine, wineserver, pkill = self._require_uv_tools()
        for argv in build_uvi_cleanup_commands(wineserver, pkill):
            self._run_quiet(argv)
        time.sleep(self._cleanup_delay_s)
        self._state_dir.mkdir(parents=True, exist_ok=True)
        log_path = self._state_dir / "uvi.log"
        try:
            with open(log_path, "ab") as log:
                log.write(b"\n=== lancement UVI Workstation ===\n")
                log.flush()
                proc = subprocess.Popen(
                    build_uvi_launch_command(wine),
                    env=build_uvi_launch_env(self._env),
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    close_fds=True,
                )
        except OSError as exc:
            raise LauncherError(f"lancement UVI impossible : {exc}") from exc
        with self._lock:
            self._uvi_popen = proc

    def _stop_uvi(self) -> None:
        with self._lock:
            popen = self._uvi_popen
        if not self.is_active(Entity.UVI):
            with self._lock:
                self._uvi_popen = None
            if popen is not None:
                popen.poll()
            return
        _wine, wineserver, pkill = self._require_uv_tools()
        for argv in build_uvi_cleanup_commands(wineserver, pkill):
            self._run_quiet(argv)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and self.is_active(Entity.UVI):
            time.sleep(0.05)
        for pid in self._pgrep(UVI_PROCESS_PATTERN):
            _safe_signal(pid, signal.SIGKILL)
        if popen is not None and popen.poll() is None:
            self._terminate_pids([popen.pid], timeout=1.0)
            try:
                popen.wait(timeout=0.5)
            except (subprocess.TimeoutExpired, OSError):
                pass
        with self._lock:
            self._uvi_popen = None

    def _start_bridge(self, options: LauncherOptions) -> None:
        python = self.resolve_bridge_python()
        command = build_bridge_command(python, options)
        env = build_bridge_env(self._env, self._bridge_dir / "src")
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        header = "\n=== " + timestamp + " " + " ".join(
            shlex.quote(part) for part in command
        ) + " ===\n"
        with self._lock:
            stale = self._bridge_process
        if stale is not None:
            stale.close()
        try:
            process = BridgeProcess.start(
                command,
                cwd=self._bridge_dir,
                env=env,
                log_path=self._log_path,
                header=header.encode("utf-8"),
            )
        except OSError as exc:
            raise LauncherError(f"lancement bridge impossible : {exc}") from exc
        with self._lock:
            self._bridge_popen = process.popen
            self._bridge_process = process

    def send_bridge_command(self, line: str) -> bool:
        """Transmet une ligne à la console interactive du bridge lancé."""
        with self._lock:
            process = self._bridge_process
        if process is None:
            return False
        return process.send_command(line)

    def drain_bridge_output(self) -> list[str]:
        """Lignes de sortie vivante du bridge (journal fichier en parallèle)."""
        with self._lock:
            process = self._bridge_process
        if process is None:
            return []
        return process.drain_output()

    def _stop_bridge(self) -> None:
        with self._lock:
            popen = self._bridge_popen
            process = self._bridge_process
        pids = set(self._pgrep(BRIDGE_PROCESS_PATTERN))
        if popen is not None and popen.poll() is None:
            pids.add(popen.pid)
        if pids:
            self._terminate_pids(sorted(pids), timeout=self._stop_timeout_s)
        if popen is not None:
            try:
                popen.wait(timeout=0.5)
            except (subprocess.TimeoutExpired, OSError):
                pass
        if process is not None:
            process.close()
        with self._lock:
            self._bridge_popen = None
            self._bridge_process = None

    def _start_console(self) -> None:
        putty = self._putty_path()
        if putty is None:
            raise EntityUnavailable("PuTTY introuvable")
        port = find_clavicore_serial_port()
        if port is None:
            raise EntityUnavailable("Clavicore non branché")
        try:
            ensure_putty_session(self._home, serial_line=port)
        except OSError as exc:
            raise LauncherError(f"session PuTTY impossible : {exc}") from exc
        self._state_dir.mkdir(parents=True, exist_ok=True)
        command = build_putty_command(putty, port)
        log_path = self._state_dir / "putty.log"
        try:
            with open(log_path, "ab") as log:
                log.write(b"\n=== lancement PuTTY ===\n")
                log.flush()
                proc = subprocess.Popen(
                    command,
                    env=self._env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    close_fds=True,
                )
        except OSError as exc:
            raise LauncherError(f"lancement PuTTY impossible : {exc}") from exc
        with self._lock:
            self._putty_popen = proc
            self._console_port_hint = port

    def _stop_console(self) -> None:
        with self._lock:
            popen = self._putty_popen
        pids = set(self._proc_putty_pids())
        if popen is not None and popen.poll() is None:
            pids.add(popen.pid)
        if pids:
            self._terminate_pids(sorted(pids), timeout=2.0)
        if popen is not None:
            try:
                popen.wait(timeout=0.5)
            except (subprocess.TimeoutExpired, OSError):
                pass
        with self._lock:
            self._putty_popen = None

    def _terminate_pids(self, pids: Sequence[int], timeout: float) -> None:
        targets = [pid for pid in pids if pid != os.getpid() and _pid_alive(pid)]
        for pid in targets:
            _safe_signal(pid, signal.SIGTERM)
        deadline = time.monotonic() + timeout
        remaining = list(targets)
        while remaining and time.monotonic() < deadline:
            time.sleep(0.05)
            remaining = [pid for pid in remaining if _pid_alive(pid)]
        for pid in remaining:
            _safe_signal(pid, signal.SIGKILL)


# --- Service / machine d'état -------------------------------------------------


@dataclass(frozen=True)
class EntitySnapshot:
    entity: Entity
    state: EntityState
    detail: str = ""
    busy: bool = False

    @property
    def label(self) -> str:
        return STATE_LABELS_FR[self.state]

    @property
    def button_label(self) -> str:
        return "Arrêter" if self.state is EntityState.ACTIVE else "Démarrer"


class LauncherService:
    """Coordonne les trois entités ; testable avec un backend factice."""

    def __init__(
        self,
        backend: LauncherBackend,
        options_provider: Callable[[], LauncherOptions] | None = None,
    ) -> None:
        self._backend = backend
        self._options_provider = options_provider
        self._state_lock = threading.Lock()
        self._locks: dict[Entity, threading.Lock] = {
            entity: threading.Lock() for entity in Entity
        }
        self._busy: dict[Entity, str] = {}
        self._errors: dict[Entity, str] = {}

    def _current_options(self) -> LauncherOptions:
        if self._options_provider is None:
            return LauncherOptions()
        return self._options_provider()

    def snapshot(self, entity: Entity) -> EntitySnapshot:
        with self._state_lock:
            busy = self._busy.get(entity)
            error = self._errors.get(entity)
        if busy is not None:
            return EntitySnapshot(entity, EntityState.PENDING, busy, busy=True)
        if self._backend.is_active(entity):
            return EntitySnapshot(
                entity, EntityState.ACTIVE, self._backend.active_detail(entity)
            )
        if error:
            return EntitySnapshot(entity, EntityState.STOPPED, error)
        reason = self._backend.unavailable_reason(entity)
        if reason:
            return EntitySnapshot(entity, EntityState.WAITING, reason)
        return EntitySnapshot(entity, EntityState.STOPPED, "")

    def start(self, entity: Entity) -> bool:
        lock = self._locks[entity]
        if not lock.acquire(blocking=False):
            return False
        try:
            with self._state_lock:
                self._busy[entity] = "démarrage…"
                self._errors.pop(entity, None)
            if self._backend.is_active(entity):
                return False
            reason = self._backend.unavailable_reason(entity)
            if reason:
                return False
            self._backend.start(entity, self._current_options())
            return True
        except EntityUnavailable:
            return False
        except LauncherError as exc:
            with self._state_lock:
                self._errors[entity] = str(exc)
            return False
        except Exception as exc:  # noqa: BLE001  # pragma: no cover - garde-fou UI
            with self._state_lock:
                self._errors[entity] = f"erreur : {exc}"
            return False
        finally:
            with self._state_lock:
                self._busy.pop(entity, None)
            lock.release()

    def restart(self, entity: Entity) -> bool:
        """Redémarre une entité active pour appliquer les options courantes."""
        lock = self._locks[entity]
        if not lock.acquire(blocking=False):
            return False
        try:
            with self._state_lock:
                self._busy[entity] = "redémarrage…"
                self._errors.pop(entity, None)
            if not self._backend.is_active(entity):
                return False
            self._backend.stop(entity)
            reason = self._backend.unavailable_reason(entity)
            if reason:
                with self._state_lock:
                    self._errors[entity] = reason
                return False
            self._backend.start(entity, self._current_options())
            return True
        except EntityUnavailable:
            return False
        except LauncherError as exc:
            with self._state_lock:
                self._errors[entity] = str(exc)
            return False
        except Exception as exc:  # noqa: BLE001  # pragma: no cover - garde-fou UI
            with self._state_lock:
                self._errors[entity] = f"erreur : {exc}"
            return False
        finally:
            with self._state_lock:
                self._busy.pop(entity, None)
            lock.release()

    def stop(self, entity: Entity) -> bool:
        lock = self._locks[entity]
        lock.acquire()
        try:
            with self._state_lock:
                self._busy[entity] = "arrêt…"
                self._errors.pop(entity, None)
            self._backend.stop(entity)
            return True
        except LauncherError as exc:
            with self._state_lock:
                self._errors[entity] = str(exc)
            return False
        except Exception as exc:  # noqa: BLE001  # pragma: no cover - garde-fou UI
            with self._state_lock:
                self._errors[entity] = f"erreur : {exc}"
            return False
        finally:
            with self._state_lock:
                self._busy.pop(entity, None)
            lock.release()

    def start_missing(self) -> list[Entity]:
        started: list[Entity] = []
        for entity in START_ORDER:
            if self._backend.is_active(entity):
                continue
            if self.start(entity):
                started.append(entity)
        return started

    def stop_all(self) -> None:
        for entity in STOP_ORDER:
            self.stop(entity)

    def snapshots(self) -> dict[Entity, EntitySnapshot]:
        return {entity: self.snapshot(entity) for entity in Entity}
