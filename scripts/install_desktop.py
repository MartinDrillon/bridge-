#!/usr/bin/env python3
"""Installe/désinstalle l'icône de bureau et de menu « Clavicore » (sans sudo).

Réversible :
  python3 bridge/scripts/install_desktop.py
  python3 bridge/scripts/install_desktop.py --uninstall
  python3 bridge/scripts/install_desktop.py --uninstall --purge
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

APP_FILENAME = "clavicore.desktop"


def bridge_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _desktop_quote(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("`", "\\`")
        .replace("$", "\\$")
    )
    return f'"{escaped}"'


def _candidate_pythons(bridge_dir: Path) -> list[str]:
    candidates: list[str] = []
    override = os.environ.get("CLAVICORE_PYTHON")
    if override:
        candidates.append(override)
    candidates.extend(
        [
            str(bridge_dir.parent / ".venv" / "bin" / "python"),
            str(bridge_dir / ".venv" / "bin" / "python"),
            sys.executable,
            "/usr/bin/python3",
        ]
    )
    seen: set[str] = set()
    ordered: list[str] = []
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        ordered.append(candidate)
    return ordered


def _python_works(python: str, import_line: str) -> bool:
    if "/" in python and not Path(python).is_file():
        return False
    try:
        result = subprocess.run(
            [python, "-c", import_line],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def select_launcher_python(bridge_dir: Path) -> str:
    candidates = _candidate_pythons(bridge_dir)
    for python in candidates:
        if _python_works(python, "import tkinter, yaml, hid"):
            return os.path.abspath(python) if "/" in python else python
    for python in candidates:
        if _python_works(python, "import tkinter"):
            return os.path.abspath(python) if "/" in python else python
    raise RuntimeError(
        "Aucun Python exploitable avec Tkinter (paquet python3-tk requis) ; "
        "installation refusée sans modification système."
    )


def build_desktop_entry(
    python: str,
    launcher: Path,
    icon: Path,
    bridge_dir: Path,
) -> str:
    exec_line = f"{_desktop_quote(python)} {_desktop_quote(str(launcher))}"
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.0\n"
        "Name=Clavicore\n"
        "Comment=Lance UVI Workstation, le pont Clavicore et la console PuTTY\n"
        f"Exec={exec_line}\n"
        f"Path={bridge_dir}\n"
        f"Icon={icon}\n"
        "Terminal=false\n"
        "Categories=AudioVideo;Audio;\n"
        "StartupNotify=true\n"
    )


def _home_from_env(env: Mapping[str, str], home: Path | None) -> Path:
    if home is not None:
        return Path(home).expanduser()
    return Path(env.get("HOME") or Path.home())


def resolve_apps_dir(home: Path, env: Mapping[str, str]) -> Path:
    data_home = env.get("XDG_DATA_HOME")
    base = Path(data_home).expanduser() if data_home else home / ".local" / "share"
    return base / "applications"


def resolve_desktop_dir(home: Path, env: Mapping[str, str]) -> Path:
    user_dirs = home / ".config" / "user-dirs.dirs"
    try:
        for line in user_dirs.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped.startswith("XDG_DESKTOP_DIR="):
                continue
            value = stripped.split("=", 1)[1].strip().strip('"')
            value = value.replace("$HOME", str(home))
            if value:
                path = Path(value)
                return path if path.is_absolute() else home / path
    except OSError:
        pass
    if (home / "Bureau").is_dir():
        return home / "Bureau"
    return home / "Desktop"


def _write_executable_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    os.chmod(temporary, 0o755)
    os.replace(temporary, path)


def _best_effort(argv: Sequence[str]) -> None:
    executable = argv[0]
    if shutil.which(executable) is None:
        return
    try:
        subprocess.run(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def install(
    home: Path,
    env: Mapping[str, str],
    *,
    bridge_dir: Path | None = None,
    apps_dir: Path | None = None,
    desktop_dir: Path | None = None,
    python: str | None = None,
) -> list[Path]:
    root = Path(bridge_dir).resolve() if bridge_dir is not None else bridge_root()
    launcher = root / "launcher" / "clavicore_launcher.py"
    icon = root / "assets" / "clavicore.svg"
    if not launcher.is_file():
        raise RuntimeError(f"lanceur introuvable : {launcher}")
    if not icon.is_file():
        raise RuntimeError(f"icône introuvable : {icon}")
    chosen_python = python or select_launcher_python(root)
    content = build_desktop_entry(chosen_python, launcher, icon, root)
    target_apps = apps_dir or resolve_apps_dir(home, env)
    target_desktop = desktop_dir or resolve_desktop_dir(home, env)
    installed: list[Path] = []
    apps_file = target_apps / APP_FILENAME
    desktop_file = target_desktop / APP_FILENAME
    _write_executable_file(apps_file, content)
    installed.append(apps_file)
    _write_executable_file(desktop_file, content)
    installed.append(desktop_file)
    _best_effort(["gio", "set", str(desktop_file), "metadata::trusted", "true"])
    _best_effort(["update-desktop-database", str(target_apps)])
    return installed


def uninstall(
    home: Path,
    env: Mapping[str, str],
    *,
    apps_dir: Path | None = None,
    desktop_dir: Path | None = None,
    purge: bool = False,
) -> list[Path]:
    target_apps = apps_dir or resolve_apps_dir(home, env)
    target_desktop = desktop_dir or resolve_desktop_dir(home, env)
    removed: list[Path] = []
    for path in (
        target_apps / APP_FILENAME,
        target_desktop / APP_FILENAME,
    ):
        try:
            if path.exists() or path.is_symlink():
                path.unlink()
                removed.append(path)
        except OSError:
            pass
    if purge:
        extra_paths = [
            home / ".putty" / "sessions" / "Clavicore",
            home / ".config" / "clavicore" / "launcher.json",
        ]
        state_dir = home / ".local" / "state" / "clavicore"
        for path in extra_paths:
            try:
                if path.exists():
                    path.unlink()
                    removed.append(path)
            except OSError:
                pass
        if state_dir.is_dir():
            try:
                shutil.rmtree(state_dir)
                removed.append(state_dir)
            except OSError:
                pass
    _best_effort(["update-desktop-database", str(target_apps)])
    return removed


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Installe/désinstalle les entrées .desktop Clavicore (sans sudo)."
    )
    parser.add_argument("--uninstall", action="store_true", help="retire les entrées")
    parser.add_argument(
        "--purge",
        action="store_true",
        help="avec --uninstall : efface aussi config, journaux et session PuTTY",
    )
    parser.add_argument("--home", default=None, help="dossier personnel (tests)")
    parser.add_argument("--apps-dir", default=None)
    parser.add_argument("--desktop-dir", default=None)
    parser.add_argument("--python", default=None, help="interpréteur pour le .desktop")
    args = parser.parse_args(argv)
    env = os.environ
    home = _home_from_env(env, Path(args.home) if args.home else None)
    apps_dir = Path(args.apps_dir) if args.apps_dir else None
    desktop_dir = Path(args.desktop_dir) if args.desktop_dir else None
    if args.uninstall:
        removed = uninstall(
            home, env, apps_dir=apps_dir, desktop_dir=desktop_dir, purge=args.purge
        )
        for path in removed:
            print(f"retiré : {path}")
        if not removed:
            print("rien à retirer")
        return 0
    try:
        installed = install(
            home,
            env,
            apps_dir=apps_dir,
            desktop_dir=desktop_dir,
            python=args.python,
        )
    except RuntimeError as exc:
        print(f"erreur : {exc}", file=sys.stderr)
        return 2
    for path in installed:
        print(f"installé : {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
