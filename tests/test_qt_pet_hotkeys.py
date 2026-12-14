"""桌宠控制器对软件事件的反应；全局热键注册的成败分支（监听线程换假的）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QRect

from lcsay.hotkey import HotkeyError
from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui import hotkeys as hotkeys_module
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.pet import controller as pet_module


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(ui_lang="zh"))
    ensure_controllers(context)
    yield context
    context._save_timer.stop()
    set_language(previous)


# ---------------------------------------------------------------- 桌宠
def test_pet_reacts_to_the_app(qtbot, ctx, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(pet_module.winrects, "obstacles", lambda *_a: [])
    busy = [False]
    monkeypatch.setattr(pet_module, "fullscreen_busy", lambda: busy[0])
    pet = pet_module.PetController(ctx, clock=lambda: now[0])
    s = ctx.settings
    pet.sync()                                              # 没启用
    pet._on_event("published", {})
    pet.tick()
    pet.say("x")
    s.pet_enabled, s.pet_hit_windows, s.pet_bubble = True, True, True
    s.pet_x, s.pet_y = -1, -1
    pet.sync()
    qtbot.addWidget(pet.window)
    pet.sync()

    def step(seconds=1.0, times=3):
        for _ in range(times):
            now[0] += seconds
            pet.tick()

    step()
    for name, data in (("caption", {"final": False}), ("speaker_caption", {"final": True}),
                       ("published", {"dst": "d", "src": "s", "channel": "mic"}),
                       ("published", {"dst": "d", "src": "s", "channel": "speaker"}),
                       ("chatbox_page", {"pages": 2, "text": "p"}),
                       ("chatbox_live", {"text": "live"}), ("untranslated", {}),
                       ("error", {"message": "bad"}), ("other", None)):
        pet._on_event(name, data)
        step(0.1, 1)
    s.pet_bubble_speaker = s.pet_bubble_errors = True
    pet._on_event("published", {"dst": "d", "src": "s", "channel": "speaker"})
    pet._on_event("error", {"message": "bad"})
    for _ in range(120):
        pet._count()
    pet._on_state({"phase": "recording", "level": 0.5})
    pet._on_speaker(True)
    pet._on_setting("pet_size")
    pet._on_setting("unrelated")

    pet._drag_start()
    now[0] += 0.02
    pet._drag(100, 100)
    now[0] += 0.5
    pet._drag_end()
    step(0.05, 30)
    pet.window.clicked.emit()
    pet.window.petted.emit()

    room = SimpleNamespace(arrived_at=1.0, world="w")
    ctx.engine = SimpleNamespace(journal=SimpleNamespace(
        roster=SimpleNamespace(room=lambda: room)))
    s.vrchat_roster_enabled = True
    step(5.0, 2)
    assert pet._world == "w"
    s.pet_hide_fullscreen = True
    busy[0] = True
    step(5.0, 2)
    assert pet._hidden
    pet.say("hidden")
    busy[0] = False
    step(5.0, 2)
    s.pet_bubble = False
    pet.sync()
    s.pet_x, s.pet_y = 10, 10
    assert pet._start_position() == (10.0, 10.0)
    s.pet_enabled = False
    pet.sync()
    assert pet.window is None
    s.pet_enabled = True
    pet.sync()
    pet.close()
    pet.sync()
    assert pet.window is None and isinstance(QRect(), QRect)
    ctx.engine = None


# ---------------------------------------------------------------- 热键
class Listener:
    errors: dict = {}  # noqa: RUF012
    made: list = []  # noqa: RUF012

    def __init__(self, spec, callback, hotkey_id=0, on_release=None):
        self.spec, self.callback, self.on_release = spec, callback, on_release
        self.stopped = False
        Listener.made.append(self)

    def start(self):
        pass

    def wait_ready(self):
        if self.spec in Listener.errors:
            raise Listener.errors[self.spec]

    def stop(self):
        self.stopped = True
        if self.spec == "ctrl+alt+9":
            raise RuntimeError


@pytest.fixture
def keys(ctx, monkeypatch):
    Listener.errors, Listener.made = {}, []
    monkeypatch.setattr(hotkeys_module, "HotkeyListener", Listener)
    return hotkeys_module.HotkeyController(ctx)


def test_hotkeys_register_and_report(ctx, keys):
    said: list = []
    ctx.status.connect(said.append)
    s = ctx.settings
    s.soundpad_items = [{"id": "a", "name": "A", "hotkey": "ctrl+alt+1"},
                        {"id": "b", "name": "B", "hotkey": s.hotkey},
                        {"id": "c", "name": "C", "hotkey": ""}]
    keys.register_all()
    assert "sound:a" in keys.listeners and keys.notes["sound:b"][1] is False
    for listener in list(Listener.made):
        listener.callback()
        if listener.on_release:
            listener.on_release()
    s.mode = "hold"
    keys._main_down()
    assert keys.main_label()
    keys._on_setting("soundpad_hotkeys")
    keys._on_setting("other")
    keys.stop_all()


@pytest.mark.parametrize("error", [HotkeyError("taken", owner="QQ"), RuntimeError("odd")])
def test_every_row_can_fail(ctx, keys, monkeypatch, error):
    for name in list(hotkeys_module.OPTIONAL):
        note = hotkeys_module.OPTIONAL[name][1]
        monkeypatch.setitem(hotkeys_module.OPTIONAL, name, (lambda _s: True, note))
    ctx.settings.soundpad_items = [{"id": "a", "name": "A", "hotkey": "ctrl+alt+8"}]
    Listener.errors = {spec: error for spec in [
        *(hotkeys_module.canonical(v) for v in hotkeys_module.HOTKEY_DEFAULTS.values()),
        "ctrl+alt+8"]}
    for name, _label in hotkeys_module.HOTKEY_ROWS:
        setattr(ctx.settings, name, "")
    keys.register_all()
    assert not keys.listeners


def test_optional_keys_come_and_go(ctx, keys, monkeypatch):
    key = next(iter(hotkeys_module.OPTIONAL))
    note = hotkeys_module.OPTIONAL[key][1]
    wanted = [True]
    monkeypatch.setitem(hotkeys_module.OPTIONAL, key, (lambda _s: wanted[0], note))
    keys.register_all()
    keys.sync_optional(key)
    assert key in keys.listeners
    keys.applied[key] = keys.applied["hotkey"]
    keys.sync_optional(key)
    assert keys.notes[key][1] is False
    wanted[0] = False
    keys.sync_optional(key)
    assert keys.notes[key][1] is None
    keys.listeners["x"] = Listener("ctrl+alt+9", lambda: None)
    keys.stop_all()
    ctx.settings.hotkey = ctx.settings.speaker_hotkey
    keys.register_all()
