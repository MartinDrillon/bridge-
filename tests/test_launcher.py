from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import ClassVar

import clavicore_bridge.launcher as launcher_module
from clavicore_bridge.launcher import (
    SESSION_NAME,
    BridgeProcess,
    Entity,
    EntityState,
    EntityUnavailable,
    LauncherError,
    LauncherOptions,
    LauncherService,
    SystemBackend,
    build_bridge_command,
    build_bridge_env,
    build_putty_command,
    build_uvi_cleanup_commands,
    build_uvi_launch_command,
    build_uvi_launch_env,
    default_bridge_log_path,
    default_config_path,
    ensure_putty_session,
    find_clavicore_serial_port,
    load_options,
    pid_matches_putty_cmdline,
    putty_session_path,
    save_options,
)


class FakeBackend:
    def __init__(self) -> None:
        self.active: dict[Entity, bool] = {entity: False for entity in Entity}
        self.started: list[tuple[Entity, LauncherOptions]] = []
        self.stopped: list[Entity] = []
        self.serial_port: str | None = "/dev/ttyACM0"
        self.putty_available = True
        self.fail_start: dict[Entity, Exception] = {}
        self.details: dict[Entity, str] = {entity: "" for entity in Entity}

    def is_active(self, entity: Entity) -> bool:
        return self.active[entity]

    def unavailable_reason(self, entity: Entity) -> str | None:
        if entity is Entity.CONSOLE:
            if not self.putty_available:
                return "PuTTY introuvable"
            if self.serial_port is None:
                return "Clavicore non branché"
        return None

    def active_detail(self, entity: Entity) -> str:
        return self.details[entity]

    def start(self, entity: Entity, options: LauncherOptions) -> None:
        self.started.append((entity, options))
        failure = self.fail_start.get(entity)
        if failure is not None:
            raise failure
        self.active[entity] = True

    def stop(self, entity: Entity) -> None:
        self.stopped.append(entity)
        self.active[entity] = False


# --- Port série simulé (sysfs) -----------------------------------------------


def _add_tty(
    sysfs: Path,
    dev: Path,
    name: str,
    vid: str,
    pid: str,
    *,
    identity_files: bool = False,
) -> None:
    base = sysfs / "devices" / "usb1" / "1-2"
    iface = base / f"{name}:1.0"
    iface.mkdir(parents=True, exist_ok=True)
    if identity_files:
        (base / "idVendor").write_text(f"{vid}\n", encoding="utf-8")
        (base / "idProduct").write_text(f"{pid}\n", encoding="utf-8")
    else:
        (iface / "uevent").write_text(
            f"DEVTYPE=usb_interface\nPRODUCT={vid}/{pid}/100\n",
            encoding="utf-8",
        )
    tty = sysfs / "class" / "tty" / name
    tty.mkdir(parents=True, exist_ok=True)
    device = tty / "device"
    if not device.exists():
        device.symlink_to(iface)
    (dev / name).write_text("", encoding="utf-8")


def test_serial_port_detection_from_sysfs_vid_pid(tmp_path: Path):
    sysfs = tmp_path / "sys"
    dev = tmp_path / "dev"
    dev.mkdir()
    _add_tty(sysfs, dev, "ttyACM0", "1234", "5678")
    _add_tty(sysfs, dev, "ttyACM1", "cafe", "4012")
    assert find_clavicore_serial_port(sysfs, dev) == str(dev / "ttyACM1")


def test_serial_port_detection_supports_idvendor_idproduct_files(tmp_path: Path):
    sysfs = tmp_path / "sys"
    dev = tmp_path / "dev"
    dev.mkdir()
    _add_tty(sysfs, dev, "ttyACM0", "CAFE", "4012", identity_files=True)
    assert find_clavicore_serial_port(sysfs, dev) == str(dev / "ttyACM0")


def test_serial_port_detection_ignores_other_devices(tmp_path: Path):
    sysfs = tmp_path / "sys"
    dev = tmp_path / "dev"
    dev.mkdir()
    _add_tty(sysfs, dev, "ttyACM0", "1a2b", "3c4d")
    assert find_clavicore_serial_port(sysfs, dev) is None


def test_serial_port_fallback_to_by_id(tmp_path: Path):
    sysfs = tmp_path / "sys"
    dev = tmp_path / "dev"
    (sysfs / "class" / "tty").mkdir(parents=True)
    (dev / "serial" / "by-id").mkdir(parents=True)
    target = dev / "ttyACM4"
    target.write_text("", encoding="utf-8")
    by_id = (
        dev
        / "serial"
        / "by-id"
        / "usb-Clavicore_Clavicore_Keyboard_Clavicore-001-if02"
    )
    by_id.symlink_to(target)
    assert find_clavicore_serial_port(sysfs, dev) == str(by_id)


# --- Configuration et commandes ----------------------------------------------


def test_options_persistence_and_corrupt_file(tmp_path: Path):
    path = tmp_path / "config" / "launcher.json"
    options = LauncherOptions(verbose=True, no_console=True, dry_run=False)
    save_options(path, options)
    assert load_options(path) == options
    assert load_options(tmp_path / "missing.json") == LauncherOptions()
    path.write_text("{invalide", encoding="utf-8")
    assert load_options(path) == LauncherOptions()
    path.write_text('{"verbose": "oui", "dry_run": true}', encoding="utf-8")
    assert load_options(path) == LauncherOptions(verbose=False, dry_run=True)
    path.write_text('{"verbose": true}', encoding="utf-8")
    loaded = load_options(path)
    assert loaded == LauncherOptions(verbose=True)
    assert build_bridge_command("/venv/bin/python", loaded) == [
        "/venv/bin/python",
        "-m",
        "clavicore_bridge",
        "run",
        "--verbose",
    ]


def test_xdg_config_and_log_paths(tmp_path: Path):
    env = {
        "HOME": str(tmp_path / "home"),
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
    }
    assert default_config_path(env) == tmp_path / "cfg" / "clavicore" / "launcher.json"
    assert (
        default_bridge_log_path(env)
        == tmp_path / "state" / "clavicore" / "bridge.log"
    )
    assert (
        default_config_path({"HOME": str(tmp_path / "home")})
        == tmp_path / "home" / ".config" / "clavicore" / "launcher.json"
    )


def test_bridge_command_options_mapping():
    python = "/opt/venv/bin/python"
    assert build_bridge_command(python, LauncherOptions()) == [
        python,
        "-m",
        "clavicore_bridge",
        "run",
    ]
    assert build_bridge_command(
        python, LauncherOptions(verbose=True, no_console=True, dry_run=True)
    ) == [
        python,
        "-m",
        "clavicore_bridge",
        "run",
        "--verbose",
        "--no-console",
        "--dry-run",
    ]
    assert build_bridge_command(python, LauncherOptions(verbose=True))[-1] == "--verbose"
    assert build_bridge_command(python, LauncherOptions(no_console=True))[-1] == "--no-console"
    assert build_bridge_command(python, LauncherOptions(dry_run=True))[-1] == "--dry-run"


def test_bridge_env_sets_pythonpath():
    src = Path("/repo/bridge/src")
    assert build_bridge_env({"PATH": "/usr/bin"}, src)["PYTHONPATH"] == str(src)
    env = build_bridge_env({"PYTHONPATH": "/old"}, src)
    assert env["PYTHONPATH"] == f"{src}{os.pathsep}/old"


def test_uvi_commands_and_env():
    assert build_uvi_cleanup_commands("/opt/wine/bin/wineserver") == [
        ["/opt/wine/bin/wineserver", "-k"],
        ["pkill", "-9", "-f", "UVI|iLok|wineserver"],
    ]
    assert build_uvi_launch_command("/opt/wine/bin/wine") == [
        "/opt/wine/bin/wine",
        r"C:\Program Files\UVI Player\UVI Player.exe",
    ]
    env = build_uvi_launch_env({"PATH": "/usr/bin", "WINEDEBUG": "fixme"})
    assert env["WINEDEBUG"] == "-all"
    assert env["PATH"] == "/usr/bin"


def test_putty_command_and_session_settings(tmp_path: Path):
    port = "/dev/ttyACM0"
    assert build_putty_command("/usr/bin/putty", port) == [
        "/usr/bin/putty",
        "-load",
        SESSION_NAME,
        "-serial",
        port,
        "-sercfg",
        "115200,8,n,1,N",
    ]
    home = tmp_path / "home"
    session = ensure_putty_session(home, serial_line=port)
    assert session == putty_session_path(home) == home / ".putty" / "sessions" / "Clavicore"
    values = dict(
        line.split("=", 1)
        for line in session.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    assert values["Protocol"] == "serial"
    assert values["SerialLine"] == port
    assert values["SerialSpeed"] == "115200"
    assert values["SerialDataBits"] == "8"
    assert values["SerialStopHalfbits"] == "2"
    assert values["SerialParity"] == "0"
    assert values["SerialFlowControl"] == "0"
    assert values["LocalEcho"] == "0"
    assert values["LocalEdit"] == "0"


def test_putty_session_merge_preserves_existing_keys(tmp_path: Path):
    home = tmp_path / "home"
    session = ensure_putty_session(home, serial_line="/dev/ttyACM0")
    session.write_text(
        "CustomSetting=yes\nLocalEcho=0\nLocalEdit=0\n", encoding="utf-8"
    )
    ensure_putty_session(home, serial_line="/dev/ttyACM1")
    values = dict(
        line.split("=", 1)
        for line in session.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    assert values["CustomSetting"] == "yes"
    assert values["LocalEcho"] == "0"
    assert values["LocalEdit"] == "0"
    assert values["SerialLine"] == "/dev/ttyACM1"


def test_putty_process_matching():
    assert pid_matches_putty_cmdline(
        ["/usr/bin/putty", "-load", "Clavicore", "-serial", "/dev/ttyACM0"]
    )
    assert pid_matches_putty_cmdline(["putty", "-serial", "/dev/ttyACM0"])
    assert not pid_matches_putty_cmdline(["/usr/bin/putty", "user@example.org"])
    assert not pid_matches_putty_cmdline(["python3", "-m", "putty"])


# --- Machine d'état -----------------------------------------------------------


def test_start_missing_skips_active_and_follows_order():
    backend = FakeBackend()
    backend.active[Entity.UVI] = True
    service = LauncherService(backend)
    started = service.start_missing()
    assert started == [Entity.BRIDGE, Entity.CONSOLE]
    assert [entity for entity, _ in backend.started] == [Entity.BRIDGE, Entity.CONSOLE]
    assert service.snapshot(Entity.UVI).state is EntityState.ACTIVE
    assert service.snapshot(Entity.BRIDGE).state is EntityState.ACTIVE
    assert service.snapshot(Entity.CONSOLE).state is EntityState.ACTIVE
    assert service.start_missing() == []
    assert [entity for entity, _ in backend.started] == [Entity.BRIDGE, Entity.CONSOLE]


def test_start_missing_order_uvi_bridge_console():
    backend = FakeBackend()
    service = LauncherService(backend)
    assert service.start_missing() == [Entity.UVI, Entity.BRIDGE, Entity.CONSOLE]
    assert [entity for entity, _ in backend.started] == [
        Entity.UVI,
        Entity.BRIDGE,
        Entity.CONSOLE,
    ]


def test_stop_all_stops_preexisting_active_entities():
    backend = FakeBackend()
    for entity in Entity:
        backend.active[entity] = True
    service = LauncherService(backend)
    snapshots = service.snapshots()
    assert all(snap.state is EntityState.ACTIVE for snap in snapshots.values())
    assert all(snap.label == "actif" for snap in snapshots.values())
    assert service.start_missing() == []
    assert backend.started == []
    service.stop_all()
    assert backend.stopped == [Entity.CONSOLE, Entity.BRIDGE, Entity.UVI]
    assert all(not backend.active[entity] for entity in Entity)
    assert all(
        service.snapshot(entity).state is EntityState.STOPPED for entity in Entity
    )


def test_option_change_restarts_active_bridge_with_new_command():
    backend = FakeBackend()
    current = {"options": LauncherOptions()}
    service = LauncherService(backend, lambda: current["options"])
    assert service.start(Entity.BRIDGE) is True
    assert backend.active[Entity.BRIDGE] is True

    current["options"] = LauncherOptions(verbose=True)
    assert service.restart(Entity.BRIDGE) is True

    assert backend.stopped == [Entity.BRIDGE]
    assert backend.started[-1] == (Entity.BRIDGE, LauncherOptions(verbose=True))
    assert backend.active[Entity.BRIDGE] is True
    assert build_bridge_command("/venv/bin/python", backend.started[-1][1]) == [
        "/venv/bin/python",
        "-m",
        "clavicore_bridge",
        "run",
        "--verbose",
    ]
    assert service.snapshot(Entity.BRIDGE).state is EntityState.ACTIVE


def test_restart_inactive_bridge_does_nothing():
    backend = FakeBackend()
    service = LauncherService(backend, lambda: LauncherOptions(verbose=True))
    assert service.restart(Entity.BRIDGE) is False
    assert backend.started == []
    assert backend.stopped == []
    assert backend.active[Entity.BRIDGE] is False


def test_stop_one_entity_leaves_others_active():
    backend = FakeBackend()
    for entity in Entity:
        backend.active[entity] = True
    service = LauncherService(backend)
    assert service.stop(Entity.BRIDGE) is True
    assert backend.stopped == [Entity.BRIDGE]
    assert backend.active[Entity.UVI] is True
    assert backend.active[Entity.CONSOLE] is True
    assert service.snapshot(Entity.BRIDGE).state is EntityState.STOPPED
    assert service.snapshot(Entity.UVI).state is EntityState.ACTIVE


def test_external_close_reflected_in_snapshot():
    backend = FakeBackend()
    for entity in Entity:
        backend.active[entity] = True
    service = LauncherService(backend)
    backend.active[Entity.UVI] = False
    backend.active[Entity.BRIDGE] = False
    backend.active[Entity.CONSOLE] = False
    for entity in Entity:
        snapshot = service.snapshot(entity)
        assert snapshot.state is EntityState.STOPPED
        assert snapshot.label == "arrêté"


def test_console_waits_without_port_or_putty_and_retries_on_start():
    backend = FakeBackend()
    backend.serial_port = None
    service = LauncherService(backend)
    waiting = service.snapshot(Entity.CONSOLE)
    assert waiting.state is EntityState.WAITING
    assert waiting.label == "en attente"
    assert "Clavicore non branché" in waiting.detail
    assert service.snapshot(Entity.UVI).state is EntityState.STOPPED
    assert service.snapshot(Entity.BRIDGE).state is EntityState.STOPPED
    assert service.start(Entity.CONSOLE) is False
    assert backend.started == []

    backend.putty_available = False
    backend.serial_port = "/dev/ttyACM0"
    assert "PuTTY introuvable" in service.snapshot(Entity.CONSOLE).detail
    assert service.start(Entity.CONSOLE) is False

    backend.putty_available = True
    assert service.snapshot(Entity.CONSOLE).state is EntityState.STOPPED
    assert service.start(Entity.CONSOLE) is True
    assert service.snapshot(Entity.CONSOLE).state is EntityState.ACTIVE


def test_start_already_active_does_not_call_backend():
    backend = FakeBackend()
    backend.active[Entity.UVI] = True
    service = LauncherService(backend)
    assert service.start(Entity.UVI) is False
    assert backend.started == []


def test_start_uses_options_provider_and_reports_errors():
    backend = FakeBackend()
    options = LauncherOptions(verbose=True, no_console=True)
    service = LauncherService(backend, lambda: options)
    assert service.start(Entity.BRIDGE) is True
    assert backend.started[-1] == (Entity.BRIDGE, options)

    backend.active[Entity.UVI] = False
    backend.fail_start[Entity.UVI] = LauncherError("wine en échec")
    assert service.start(Entity.UVI) is False
    failed = service.snapshot(Entity.UVI)
    assert failed.state is EntityState.STOPPED
    assert failed.detail == "wine en échec"
    backend.fail_start.pop(Entity.UVI)
    assert service.start(Entity.UVI) is True
    assert service.snapshot(Entity.UVI).state is EntityState.ACTIVE


def test_unavailable_error_keeps_waiting_state():
    backend = FakeBackend()

    def raise_unavailable(entity: Entity, options: LauncherOptions) -> None:
        backend.started.append((entity, options))
        raise EntityUnavailable("Clavicore non branché")

    backend.start = raise_unavailable  # type: ignore[method-assign]
    backend.serial_port = "/dev/ttyACM0"
    service = LauncherService(backend)
    assert service.start(Entity.CONSOLE) is False
    assert service.snapshot(Entity.CONSOLE).state is EntityState.STOPPED


# --- Console bridge du lanceur (PTY) ------------------------------------------


def test_bridge_console_pty_send_receive_and_log_mirror(tmp_path: Path):
    log_path = tmp_path / "bridge.log"
    script = (
        "import sys\n"
        "print('TTY=' + str(sys.stdin.isatty()), flush=True)\n"
        "print('OUT2', flush=True)\n"
        "for line in sys.stdin:\n"
        "    print('REPLY:' + line.strip(), flush=True)\n"
    )
    process = BridgeProcess.start(
        [sys.executable, "-u", "-c", script],
        cwd=tmp_path,
        env=dict(os.environ),
        log_path=log_path,
        header=b"=== test ===\n",
    )
    try:
        deadline = time.monotonic() + 5.0
        lines: list[str] = []
        while time.monotonic() < deadline and not any("TTY=True" in l for l in lines):
            lines.extend(process.drain_output())
            time.sleep(0.02)
        assert any("TTY=True" in line for line in lines), lines
        assert process.send_command("status") is True
        replies: list[str] = []
        while time.monotonic() < deadline and not any(
            "REPLY:status" in l for l in replies
        ):
            replies.extend(process.drain_output())
            time.sleep(0.02)
        assert any("REPLY:status" in line for line in replies), replies
    finally:
        process.popen.terminate()
        try:
            process.popen.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.popen.kill()
            process.popen.wait(timeout=2)
        process.close()
    log_text = log_path.read_text(encoding="utf-8")
    assert "=== test ===" in log_text
    assert "TTY=True" in log_text
    assert "REPLY:status" in log_text


def test_system_backend_console_methods_delegate(tmp_path: Path, monkeypatch):
    class FakePopen:
        pid = 4242

        def poll(self):
            return None

    class FakeBridgeProcess:
        instances: ClassVar[list[FakeBridgeProcess]] = []

        def __init__(self) -> None:
            self.popen = FakePopen()
            self.sent: list[str] = []
            self.lines: list[str] = ["ligne 1", "ligne 2"]
            self.closed = False

        @classmethod
        def start(cls, command, *, cwd, env, log_path, header=b""):
            process = cls()
            process.command = list(command)
            process.cwd = cwd
            process.env = env
            process.log_path = log_path
            process.header = header
            cls.instances.append(process)
            return process

        def send_command(self, line: str) -> bool:
            self.sent.append(line)
            return True

        def drain_output(self) -> list[str]:
            lines = self.lines
            self.lines = []
            return lines

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(launcher_module, "BridgeProcess", FakeBridgeProcess)
    backend = SystemBackend(
        bridge_dir=Path(__file__).resolve().parents[1],
        env={"HOME": str(tmp_path), "PATH": os.environ.get("PATH", "")},
        home=tmp_path,
        state_dir=tmp_path / "state",
    )
    assert backend.send_bridge_command("status") is False
    assert backend.drain_bridge_output() == []

    backend._start_bridge(LauncherOptions(verbose=True))
    fake = FakeBridgeProcess.instances[-1]
    assert "--verbose" in fake.command
    assert backend.send_bridge_command("status") is True
    assert fake.sent == ["status"]
    assert backend.drain_bridge_output() == ["ligne 1", "ligne 2"]
    assert backend.drain_bridge_output() == []

    backend._start_bridge(LauncherOptions(verbose=False, dry_run=True))
    restarted = FakeBridgeProcess.instances[-1]
    assert fake.closed is True
    assert restarted is not fake
    assert "--verbose" not in restarted.command
    assert "--dry-run" in restarted.command
    assert backend.send_bridge_command("help") is True
    assert restarted.sent == ["help"]
    assert backend._bridge_process is restarted


# --- Installateur .desktop ----------------------------------------------------


def _load_installer():
    path = Path(__file__).resolve().parents[1] / "scripts" / "install_desktop.py"
    spec = importlib.util.spec_from_file_location("install_desktop", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["install_desktop"] = module
    spec.loader.exec_module(module)
    return module


def test_desktop_installer_reversible(tmp_path: Path):
    installer = _load_installer()
    home = tmp_path / "home"
    home.mkdir()
    (home / "Bureau").mkdir()
    (home / ".config").mkdir()
    (home / ".config" / "user-dirs.dirs").write_text(
        'XDG_DESKTOP_DIR="$HOME/Bureau"\n', encoding="utf-8"
    )
    env = {"HOME": str(home)}
    assert installer.resolve_desktop_dir(home, env) == home / "Bureau"
    installed = installer.install(home, env, python="/usr/bin/python3")
    assert len(installed) == 2
    for path in installed:
        assert path.is_file()
        assert os.access(path, os.X_OK)
        text = path.read_text(encoding="utf-8")
        assert "Name=Clavicore" in text
        assert "clavicore_launcher.py" in text
    removed = installer.uninstall(home, env)
    assert len(removed) == 2
    assert not any(path.exists() for path in removed)
    assert installer.uninstall(home, env) == []
