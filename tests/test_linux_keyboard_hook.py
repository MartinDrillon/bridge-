from __future__ import annotations

import queue
import time
from dataclasses import dataclass

import clavicore_bridge.linux_keyboard_hook as linux_hook
from clavicore_bridge.geometry import GeometryTable, default_geometry_path
from clavicore_bridge.linux_keyboard_hook import (
    EV_KEY_TYPE,
    EVDEV_MISSING_MESSAGE,
    HID_TO_LINUX_KEYCODE,
    LINUX_KEY_BACKSLASH,
    EvdevKeyboardHook,
    LinuxKeyboardFilterState,
)
from clavicore_bridge.win_keyboard_hook import KeyboardEvent, ModeChangeEvent


def make_filter(*, active: bool = False) -> LinuxKeyboardFilterState:
    geometry = GeometryTable.load(default_geometry_path())
    return LinuxKeyboardFilterState(geometry, start_active=active)


@dataclass
class FakeEvent:
    type: int
    code: int
    value: int


class FakeDevice:
    _next_fd = 100

    def __init__(
        self,
        path: str,
        *,
        name: str = "Fake Keyboard",
        keys: list[int] | None = None,
    ) -> None:
        self.path = path
        self.name = name
        self._keys = keys if keys is not None else [30, 194, 193, LINUX_KEY_BACKSLASH]
        FakeDevice._next_fd += 1
        self.fd = FakeDevice._next_fd
        self.grabbed = False
        self.grab_count = 0
        self.ungrab_count = 0
        self.closed = False
        self.events: list[FakeEvent] = []

    def capabilities(self) -> dict[int, list[int]]:
        return {EV_KEY_TYPE: list(self._keys)}

    def grab(self) -> None:
        self.grabbed = True
        self.grab_count += 1

    def ungrab(self) -> None:
        self.grabbed = False
        self.ungrab_count += 1

    def close(self) -> None:
        self.closed = True
        self.grabbed = False

    def read(self) -> list[FakeEvent]:
        events = self.events
        self.events = []
        return events


def test_f24_f23_transitions_repeats_and_releases():
    f = make_filter()
    # F24 répétition puis relâche hors mode : aucune activation.
    assert f.process_event(194, 2).mode_change is None
    assert f.music_active is False
    assert f.process_event(194, 0).mode_change is None
    assert f.music_active is False

    enter = f.process_event(194, 1)
    assert enter.consume is True
    assert enter.mode_change == ModeChangeEvent(music_active=True)
    assert f.music_active is True
    # Appui déjà tenu / répétition : pas de seconde transition.
    assert f.process_event(194, 1).mode_change is None
    assert f.process_event(194, 2).mode_change is None
    assert f.music_active is True
    assert f.process_event(194, 0).mode_change is None

    exit_event = f.process_event(193, 1)
    assert exit_event.consume is True
    assert exit_event.mode_change == ModeChangeEvent(music_active=False)
    assert f.music_active is False
    assert f.process_event(193, 1).mode_change is None
    assert f.process_event(193, 2).mode_change is None
    assert f.process_event(193, 0).mode_change is None
    assert f.music_active is False
    # F23 hors mode : consommé mais sans transition.
    outside = f.process_event(193, 1)
    assert outside.consume is True and outside.mode_change is None


def test_all_45_linux_music_codes_map_to_geometry():
    geometry = GeometryTable.load(default_geometry_path())
    f = make_filter(active=True)
    mapped: set[int] = set()
    for key in geometry.play_keys():
        assert key.music_hid is not None
        code = HID_TO_LINUX_KEYCODE[key.music_hid]
        assert code != LINUX_KEY_BACKSLASH
        press = f.process_event(code, 1)
        assert press.consume is True
        assert press.event == KeyboardEvent(key.itemx_pos, True)
        release = f.process_event(code, 0)
        assert release.consume is True
        assert release.event == KeyboardEvent(key.itemx_pos, False)
        mapped.add(key.itemx_pos)
    assert len(mapped) == 45
    assert 11 not in mapped
    assert set(f._keycode_to_itemx.values()) == mapped
    # Touche hors mapping (par ex. ENTRÉE=28) : laissée au système.
    outside = f.process_event(28, 1)
    assert outside.consume is False and outside.event is None


def test_c_tap_pass_through_and_never_enters_music_mode():
    for active in (False, True):
        f = make_filter(active=active)
        press = f.process_event(LINUX_KEY_BACKSLASH, 1)
        assert press.consume is False
        assert press.event is None
        assert press.mode_change is None
        assert f.music_active is active
        release = f.process_event(LINUX_KEY_BACKSLASH, 0)
        assert release.consume is False
        assert release.event is None
        assert f.music_active is active
    # Hors mode, toute touche hors mapping passe.
    f = make_filter(active=False)
    assert f.process_event(30, 1).consume is False


def test_safety_modifiers_bypass_and_release_held_note():
    f = make_filter(active=True)
    # Une note tenue avant la soupape...
    press = f.process_event(30, 1)
    assert press.event == KeyboardEvent(0, True)
    # Ctrl enfoncé via événement clavier ou callback : les touches passent.
    ctrl = f.process_event(29, 1)
    assert ctrl.consume is False
    assert f.safety_bypass is True
    bypassed = f.process_event(48, 1)  # B
    assert bypassed.consume is False and bypassed.event is None
    # La relâche de la note déjà tenue est relayée pour éviter une note collée.
    released = f.process_event(30, 0)
    assert released.consume is False
    assert released.event == KeyboardEvent(0, False)
    f.process_event(29, 0)
    assert f.safety_bypass is False
    mapped = f.process_event(48, 1)
    assert mapped.consume is True
    assert mapped.event == KeyboardEvent(1, True)

    flag = [True]
    f2 = make_filter(active=True)
    f2.is_system_modifier_down = lambda: flag[0]
    assert f2.process_event(30, 1).consume is False
    flag[0] = False
    assert f2.process_event(30, 1).consume is True


def test_repetitions_and_unknown_releases_ignored():
    f = make_filter(active=True)
    press = f.process_event(30, 1)
    assert press.event == KeyboardEvent(0, True)
    assert f.process_event(30, 2).event is None
    assert f.process_event(30, 1).event is None  # déjà tenue
    release = f.process_event(30, 0)
    assert release.event == KeyboardEvent(0, False)
    assert f.process_event(30, 0).event is None  # relâche inconnue
    assert f.process_event(30, 0).consume is True
    # Une touche mappée relâchée sans appui pendant le mode est consommée
    # sans émettre d'événement.
    unknown = f.process_event(48, 0)
    assert unknown.consume is True and unknown.event is None


def _make_hook(
    filter_state: LinuxKeyboardFilterState | None = None,
    *,
    devices: dict[str, FakeDevice] | None = None,
    paths: list[str] | None = None,
    timeout_s: float = 0.2,
):
    outputs: list[str] = []
    events: queue.SimpleQueue = queue.SimpleQueue()
    state = filter_state or make_filter()
    device_map = devices or {}
    path_list = paths if paths is not None else list(device_map)

    def open_device(path: str) -> FakeDevice:
        if path not in device_map:
            raise OSError("absent")
        return device_map[path]

    hook = EvdevKeyboardHook(
        state,
        events,
        out=outputs.append,
        device_paths_fn=lambda: list(path_list),
        open_device_fn=open_device,
        scan_interval_s=60.0,
        f23_release_timeout_s=timeout_s,
    )
    return hook, events, outputs


def _drain(queue_obj: queue.SimpleQueue) -> list[object]:
    items: list[object] = []
    while True:
        try:
            items.append(queue_obj.get_nowait())
        except queue.Empty:
            return items


def test_hook_grab_ungrab_f23_release_and_timeout():
    device = FakeDevice("/dev/input/event1")
    hook, events, _outputs = _make_hook(devices={device.path: device})
    hook._scan_devices(announce=False)
    assert hook._devices == {device.path: device}

    hook._handle_key_event(device, 194, 1)
    assert device.grabbed is True and device.grab_count == 1
    assert _drain(events) == [ModeChangeEvent(music_active=True)]
    hook._handle_key_event(device, 194, 0)

    hook._handle_key_event(device, 30, 1)
    assert _drain(events) == [KeyboardEvent(0, True)]
    hook._handle_key_event(device, 30, 0)
    assert _drain(events) == [KeyboardEvent(0, False)]

    hook._handle_key_event(device, 193, 1)
    assert _drain(events) == [ModeChangeEvent(music_active=False)]
    # Grab maintenu jusqu'à la relâche de F23.
    assert device.grabbed is True and device.ungrab_count == 0
    hook._handle_key_event(device, 193, 0)
    assert device.grabbed is False and device.ungrab_count == 1

    # Timeout de sécurité si la relâche de F23 n'arrive jamais.
    hook._handle_key_event(device, 194, 1)
    hook._handle_key_event(device, 194, 0)
    assert device.grabbed is True
    hook._handle_key_event(device, 193, 1)
    assert device.grabbed is True
    hook._pending_ungrab_deadline = time.monotonic() - 1.0
    hook._check_pending_ungrab(time.monotonic())
    assert device.grabbed is False
    assert hook._pending_ungrab_deadline is None
    hook.stop()
    assert device.closed is True


def test_hook_safety_valve_releases_then_regrabs_device():
    device = FakeDevice("/dev/input/event2")
    hook, events, _ = _make_hook(devices={device.path: device})
    hook._scan_devices(announce=False)
    hook._handle_key_event(device, 194, 1)
    hook._handle_key_event(device, 194, 0)
    assert device.grabbed is True
    _drain(events)

    hook._handle_key_event(device, 29, 1)  # Ctrl
    assert device.grabbed is False
    assert device.ungrab_count == 1
    hook._handle_key_event(device, 30, 1)  # A pendant Ctrl : passe au système
    assert _drain(events) == []
    hook._handle_key_event(device, 30, 0)
    hook._handle_key_event(device, 29, 0)  # Ctrl relâché -> regrab
    assert device.grabbed is True
    assert device.grab_count == 2
    hook.stop()


def test_hook_multiple_devices_hotplug_and_disconnect_during_grab():
    dev1 = FakeDevice("/dev/input/event1")
    dev2 = FakeDevice("/dev/input/event2")
    mouse = FakeDevice("/dev/input/event3", name="Mouse", keys=[272])
    devices = {dev1.path: dev1, dev2.path: dev2, mouse.path: mouse}
    paths = [dev1.path, dev2.path, mouse.path]
    hook, events, _ = _make_hook(devices=devices, paths=paths)
    hook._scan_devices(announce=False)
    assert set(hook._devices) == {dev1.path, dev2.path}
    assert mouse.closed is True

    # Hotplug d'un nouveau clavier.
    dev3 = FakeDevice("/dev/input/event4")
    devices[dev3.path] = dev3
    paths.append(dev3.path)
    hook._scan_devices(announce=False)
    assert set(hook._devices) == {dev1.path, dev2.path, dev3.path}

    hook._handle_key_event(dev1, 194, 1)
    hook._handle_key_event(dev1, 194, 0)
    assert dev1.grabbed is True
    assert dev2.grabbed is False
    _drain(events)

    # Déconnexion pendant le grab : fermeture (libère EVIOCGRAB) + purge mode.
    hook._drop_device(dev1, "déconnecté")
    assert dev1.closed is True
    assert dev1.grabbed is False
    assert hook._filter.music_active is False
    assert _drain(events) == [ModeChangeEvent(music_active=False)]

    # Reconnexion : le chemin disparaît puis réapparaît avec un nouvel objet.
    paths.remove(dev1.path)
    hook._scan_devices(announce=False)
    dev1_new = FakeDevice(dev1.path, name="Fake Keyboard 2")
    devices[dev1.path] = dev1_new
    paths.append(dev1.path)
    hook._scan_devices(announce=False)
    assert hook._devices.get(dev1.path) is dev1_new
    hook.stop()
    assert dev1_new.closed is True


def test_hook_permission_denied_message_and_continues():
    def open_device(_path: str):
        raise PermissionError(13, "Permission denied")

    events: queue.SimpleQueue = queue.SimpleQueue()
    state = make_filter()
    hook = EvdevKeyboardHook(
        state,
        events,
        device_paths_fn=lambda: ["/dev/input/event0"],
        open_device_fn=open_device,
        scan_interval_s=60.0,
    )
    hook.start()
    try:
        assert hook.status_message is not None
        assert "/dev/input" in hook.status_message
        assert "permission" in hook.status_message.lower()
        assert "sudo usermod -aG input $USER" in hook.status_message
        assert "bridge actif sans capture" in hook.status_message
        assert hook._devices == {}
    finally:
        hook.stop()


def test_hook_evdev_missing_message(monkeypatch):
    monkeypatch.setattr(linux_hook, "_evdev", None)
    hook = EvdevKeyboardHook(
        make_filter(),
        queue.SimpleQueue(),
        device_paths_fn=list,
        open_device_fn=lambda _path: None,
    )
    hook.start()
    try:
        assert hook.status_message == EVDEV_MISSING_MESSAGE
        assert "evdev" in hook.status_message
        assert "bridge actif sans capture" in hook.status_message
    finally:
        hook.stop()

def test_lost_sentinel_release_is_resynchronized():
    f = make_filter()
    # F24 appui, relâche perdue ; F23 sort du mode.
    assert f.process_event(194, 1).mode_change == ModeChangeEvent(True)
    assert f.process_event(193, 1).mode_change == ModeChangeEvent(False)
    # La relâche perdue de F24 ne bloque pas la nouvelle entrée.
    assert f.process_event(194, 1).mode_change == ModeChangeEvent(True)
    assert f.process_event(194, 0).mode_change is None
    # F23 appui, relâche perdue ; F24 entre puis F23 ressort quand même.
    assert f.process_event(193, 1).mode_change == ModeChangeEvent(False)
    assert f.process_event(194, 1).mode_change == ModeChangeEvent(True)
    assert f.process_event(193, 1).mode_change == ModeChangeEvent(False)
