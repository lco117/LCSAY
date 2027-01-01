"""SteamVR 叠加层：手势判定、检测与连接状态机、悬浮条、主窗口镜像。全部用假后端，不要头显。"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QAbstractButton, QApplication, QComboBox, QLineEdit, QSpinBox

from lcsay.i18n import current_language, set_language
from lcsay.paths import asset_path
from lcsay.probes import BAD, OK, WARN
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers, ensure_vr
from lcsay.ui.main_window import MainWindow
from lcsay.ui.pages import page_index
from lcsay.ui.vr.controller import MAX_ERRORS, VrController
from lcsay.ui.vr.d3d import to_bgr
from lcsay.ui.vr.mirror import (
    BLOCKED,
    RENDER_SCALE,
    VR_SIZE,
    TextRequest,
    WindowMirror,
    apply_text,
)
from lcsay.vr import frame as geometry
from lcsay.vr import host, shortcuts
from lcsay.vr.gesture import ENTER, FIRE, START, STOP, ZoneEngine
from lcsay.vr.openvr_api import (
    ACTION_SET,
    AIM_ACTION,
    BUTTONS,
    HAPTIC_ACTION,
    STICK_ACTION,
    stick_direction,
)
from lcsay.vr.shortcuts import Shortcut

#: 站立、面朝 -z、头在 1.6 m 高
HEAD = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 1.6], [0.0, 0.0, 1.0, 0.0]]
#: 默认那套快捷键
DEFAULTS = shortcuts.defaults()
RIGHT_EAR = shortcuts.centers(HEAD, DEFAULTS[0])[0]
LEFT_EAR = shortcuts.centers(HEAD, DEFAULTS[0])[1]
BROW = shortcuts.centers(HEAD, DEFAULTS[1])[0]
FAR = (0.3, 1.0, -0.3)
NOTHING = {"left": False, "right": False}


def _kinds(events):
    return [(e.kind, e.hand) for e in events]


def _pressed(**buttons):
    """`_pressed(right="trigger grip")` → 引擎要的 {手: 按着的键}。"""
    return {hand: set(buttons.get(hand, "").split()) for hand in ("left", "right")}


def _zone(gesture="press", key="a", action="talk", **fields):
    fields.setdefault("size", (0.15, 0.15, 0.15))
    fields.setdefault("pos", (0.0, 0.0, 0.4))
    return Shortcut(key, action, gesture, **fields)


AHEAD = (0.0, 1.6, -0.4)        # `_zone` 默认那个圈的中心


class Run:
    """一只右手喂给引擎。"""

    def __init__(self, *items):
        self.engine, self.items = ZoneEngine(), list(items)

    def __call__(self, now, buttons="", at=AHEAD):
        events = self.engine.update(self.items, HEAD, {"right": at}, _pressed(right=buttons), now)
        return [(e.kind, e.shortcut) for e in events if e.kind != ENTER]


# ---------- 手势 ----------
def test_gesture_needs_hand_at_ear():
    g = ZoneEngine()
    assert g.update(DEFAULTS, HEAD, {"right": FAR}, _pressed(right="trigger"), 0.0) == []


def test_gesture_enter_then_fire_once_per_press():
    g = ZoneEngine()

    def step(now, buttons=""):
        return _kinds(g.update(DEFAULTS, HEAD, {"right": RIGHT_EAR}, _pressed(right=buttons), now))

    assert step(0.0) == [(ENTER, "right")]
    assert step(0.1, "trigger") == [(FIRE, "right")]
    assert step(2.0, "trigger") == []                          # 一直扣着
    step(2.1)
    assert step(2.2, "trigger") == [(FIRE, "right")]


def test_gesture_trigger_held_before_raising_does_not_fire():
    g = ZoneEngine()
    g.update(DEFAULTS, HEAD, {"left": FAR}, _pressed(left="trigger"), 0.0)
    events = g.update(DEFAULTS, HEAD, {"left": LEFT_EAR}, _pressed(left="trigger"), 0.1)
    assert _kinds(events) == [(ENTER, "left")]


def test_gesture_cooldown_and_hysteresis():
    run = Run(_zone())
    assert run(0.0, "trigger") == [(FIRE, "a")]
    run(0.1)
    assert run(0.2, "trigger") == []                           # 冷却中
    run(2.0, at=(0.18, 1.6, -0.4))                             # 圈外但没超过离开半径
    assert run.engine.inside("right") == {"a"}
    run(2.1, at=(0.5, 1.6, -0.4))
    assert not run.engine.inside("right")


def test_gesture_follows_head_rotation():
    turned = [[-1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 1.6], [0.0, 0.0, -1.0, 0.0]]  # 转身
    ear = [Shortcut("e", size=(0.12, 0.12, 0.12))]
    g = ZoneEngine()
    assert g.update(ear, turned, {"right": RIGHT_EAR}, _pressed(), 0.0) == []
    assert g.update(ear, turned, {"right": shortcuts.centers(turned, ear[0])[0]}, _pressed(), 0.1)


def test_gesture_without_tracking():
    g = ZoneEngine()
    held = _pressed(right="trigger")
    assert g.update(DEFAULTS, None, {"right": RIGHT_EAR}, held, 0.0) == []
    assert g.update(DEFAULTS, HEAD, {"right": None}, held, 1.0) == []


def test_double_press_and_long_press_share_one_zone_with_press():
    run = Run(_zone(), _zone("double", "b"), _zone("long", "c", hold_s=0.6))
    assert run(0.0, "trigger") == []                           # 还不知道是哪种
    run(0.1)
    assert run(0.25, "trigger") == [(FIRE, "b")]               # 连按两下
    run(0.3)
    assert run(2.0, "trigger") == [] and run(2.1) == []
    assert run(2.6) == [(FIRE, "a")]                           # 没等到第二下：算按一下
    assert run(4.0, "trigger") == [] and run(4.7, "trigger") == [(FIRE, "c")]
    assert run(4.8) == []


def test_hold_gesture_reports_start_and_stop_even_outside_the_zone():
    run = Run(_zone("hold"))
    assert run(0.0, "trigger") == [(START, "a")]
    assert run.engine.holding("right")
    assert run(1.0, "trigger", at=FAR) == []
    assert run(1.1, at=FAR) == [(STOP, "a")]
    run(3.0)
    run(3.1, "trigger")
    assert [(e.kind, e.shortcut) for e in run.engine.reset()] == [(STOP, "a")]


def test_touch_and_dwell_need_no_button():
    run = Run(_zone("touch"), _zone("dwell", "d", pos=(0.0, -0.5, 0.4), hold_s=1.0))
    assert run(0.0) == [(FIRE, "a")] and run(1.0) == []
    low = (0.0, 1.1, -0.4)
    assert run(2.0, at=low) == [] and run(3.1, at=low) == [(FIRE, "d")]
    assert run(9.0, at=low) == []                              # 进来一次只算一次


def test_buttons_tell_shortcuts_apart_and_chord_waits_for_both():
    run = Run(_zone(), _zone(key="g", button="grip"), _zone(key="t", button="trigger_grip"),
              _zone(key="x", button="a"))
    assert run(0.0, "a") == [(FIRE, "x")]
    run(0.1)
    assert run(1.0, "grip") == [] and run(1.2, "grip") == [(FIRE, "g")]
    run(1.3)
    assert run(3.0, "trigger") == [] and run(3.05, "trigger grip") == [(FIRE, "t")]
    run(3.1)
    assert run(5.0, "trigger") == [] and run(5.05) == [(FIRE, "a")]      # 很快松开的单键


def test_both_hands_and_one_hand_only():
    both = [_zone("both")]
    g = ZoneEngine()
    hands = {"left": AHEAD, "right": AHEAD}
    assert not [e for e in g.update(both, HEAD, hands, _pressed(left="trigger"), 0.0)
                if e.kind == FIRE]
    events = g.update(both, HEAD, hands, _pressed(left="trigger", right="trigger"), 0.1)
    assert [e.kind for e in events] == [FIRE]
    assert g.update(both, HEAD, hands, _pressed(left="trigger", right="trigger"), 2.0) == []

    run = Run(_zone(hand="left"))
    assert run(0.0, "trigger") == []


def test_swipe_fires_after_moving_far_enough_in_its_direction():
    run = Run(_zone("swipe", "s", direction="up", distance=0.2), _zone())
    assert run(0.0, "trigger") == []                           # 按一下还是滑：松开才知道
    assert run(0.1) == [(FIRE, "a")]
    run(1.2, "trigger")
    assert run(1.3, "trigger", at=(0.0, 1.7, -0.4)) == []
    assert run(1.4, "trigger", at=(0.0, 1.85, -0.4)) == [(FIRE, "s")]    # 滑出判定区也算
    run(1.5)
    run(3.0, "trigger")
    assert run(3.1, "trigger", at=(0.25, 1.6, -0.4)) == []                # 方向不对


def test_double_press_window_is_adjustable():
    run = Run(_zone(), _zone("double", "b", hold_s=0.8))
    run(0.0, "trigger")
    run(0.1)
    assert run(0.7, "trigger") == [(FIRE, "b")]


def test_stick_directions_and_capsule():
    assert stick_direction(0.0, 0.9) == "stick_up" and stick_direction(-0.8, 0.2) == "stick_left"
    assert stick_direction(0.5, 0.5) == ""
    run = Run(_zone(button="stick_up"))
    assert run(0.0, "stick_up") == [(FIRE, "a")]
    pill = Shortcut("c", pos=(0.0, 0.0, 0.0), size=(0.1, 0.3, 0.1), shape="capsule")
    assert shortcuts.ratio(pill, (0.0, 0.29, 0.0)) < 1 < shortcuts.ratio(pill, (0.09, 0.29, 0.0))
    assert shortcuts.ratio(pill, (0.09, 0.15, 0.0)) < 1 < shortcuts.ratio(pill, (0.11, 0.0, 0.0))


def test_zone_geometry_uses_unity_axes():
    front = Shortcut("f", pos=(0.0, 0.0, 0.3), size=(0.1, 0.1, 0.3), shape="box")
    assert shortcuts.world_point(HEAD, front.pos) == pytest.approx((0.0, 1.6, -0.3))   # z 是前
    assert shortcuts.ratio(front, (0.0, 0.0, 0.55)) < 1 < shortcuts.ratio(front, (0.25, 0.0, 0.3))
    turned = Shortcut("t", pos=(0.0, 0.0, 0.3), size=(0.1, 0.1, 0.3), rot=(0.0, 90.0, 0.0))
    assert shortcuts.ratio(turned, (0.25, 0.0, 0.3)) < 1 < shortcuts.ratio(turned, (0.0, 0.0, 0.55))
    mirrored = Shortcut("m", pos=(0.2, 0.0, 0.0), mirror=True, size=(0.05, 0.05, 0.05))
    assert shortcuts.ratio(mirrored, (-0.2, 0.0, 0.0)) == pytest.approx(0.0)


def test_body_anchor_ignores_looking_down():
    down = [[1.0, 0.0, 0.0, 0.0], [0.0, 0.0, 1.0, 1.6], [0.0, -1.0, 0.0, 0.0]]     # 低头 90 度
    assert shortcuts.world_point(down, (0.0, -0.4, 0.1), "body") == pytest.approx((0.0, 1.2, -0.1))
    assert shortcuts.world_point(down, (0.0, -0.4, 0.1)) != pytest.approx((0.0, 1.2, -0.1))


def test_shortcut_settings_round_trip_and_bad_values():
    s = Settings()
    assert s.vr_shortcuts is None and len(shortcuts.resolve(s)) == 4
    stored = [{"action": "ocr", "gesture": "hold", "size": [9, 9, "x"], "pos": [0, 0, 99]},
              {"action": "nope"}, "junk"]
    s = Settings.from_dict({"vr_shortcuts": stored})
    (only,) = shortcuts.resolve(s)
    assert only.gesture == "press" and only.pos == (0.0, 0.0, shortcuts.POS_LIMIT)
    assert only.size == (0.6, 0.6, 0.22)                     # 超界的收回来，认不出的换默认
    assert Settings.from_dict({"vr_shortcuts": []}).vr_shortcuts == []


# ---------- 检测与清单 ----------
def test_find_server():
    assert host.find_server({1: "steam.exe", 7: "vrserver.exe"}) == 7
    assert host.find_server({1: "steam", 9: "vrserver"}) == 9
    assert host.find_server({1: "steam.exe"}) is None


@pytest.mark.parametrize(("pid", "mine", "theirs", "expected"), [
    (None, False, None, host.ABSENT), (5, False, True, host.ELEVATED),
    (5, True, True, host.READY), (5, False, False, host.READY), (5, False, None, host.READY)])
@pytest.mark.skipif(sys.platform != "win32", reason="VR 只在 Windows 上有")
def test_server_state(monkeypatch, pid, mine, theirs, expected):
    monkeypatch.setattr(host, "find_server", lambda: pid)
    monkeypatch.setattr(host, "self_elevated", lambda: mine)
    monkeypatch.setattr(host, "is_elevated", lambda _pid: theirs)
    assert host.server_state() == expected


def test_action_manifest_and_bindings_are_consistent():
    manifest = json.loads(asset_path("vr/actions.json").read_text(encoding="utf-8"))
    names = {a["name"] for a in manifest["actions"]}
    buttons = {f"{ACTION_SET}/in/{name}" for name in BUTTONS}
    assert names == {*buttons, HAPTIC_ACTION, AIM_ACTION, STICK_ACTION}
    types = {b["controller_type"] for b in manifest["default_bindings"]}
    assert {"pico_controller", "oculus_touch"} <= types
    folder = Path(asset_path("vr/actions.json")).parent
    for entry in manifest["default_bindings"]:
        binding = json.loads((folder / entry["binding_url"]).read_text(encoding="utf-8"))
        assert binding["controller_type"] == entry["controller_type"]
        body = binding["bindings"]["/actions/lcsay"]
        paths = {s["path"] for s in body["sources"]}
        assert {"/user/hand/left/input/trigger", "/user/hand/right/input/trigger",
                "/user/hand/left/input/grip", "/user/hand/right/input/grip"} <= paths
        assert {s["inputs"]["click"]["output"] for s in body["sources"]} <= buttons
        assert all(h["output"] == HAPTIC_ACTION for h in body["haptics"])
        # 射线用指尖姿态（和游戏里的激光一个方向），两只手都要绑
        assert {(p["output"], p["path"]) for p in body["poses"]} == {
            (AIM_ACTION, "/user/hand/left/pose/tip"), (AIM_ACTION, "/user/hand/right/pose/tip")}


# ---------- 连接状态机 ----------
class FakeBackend:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.quit = False
        self.shown = False
        self.open = False
        self.pending: list[tuple] = []
        self.hands = {"left": FAR, "right": FAR}
        self.pressed = dict(NOTHING)
        self.extra: dict[str, set[str]] = {}            # 扳机以外按着的键
        self.typed = ""
        self.fail = False
        self.closed = False
        self.aims: dict = {"left": None, "right": None}

    def connect(self, manifest, folder):
        assert manifest.is_file()

    def close(self):
        self.closed = True

    def adapter_index(self):
        return 0

    def quit_requested(self):
        if self.fail:
            raise RuntimeError("boom")
        return self.quit

    def poses(self):
        return HEAD, self.hands

    def frame_head(self):
        return self.poses()[0]

    def buttons(self):
        return {hand: ({"trigger"} if self.pressed.get(hand) else set())
                | self.extra.get(hand, set()) for hand in ("left", "right")}

    def haptic(self, hand, seconds, strength):
        self.calls.append(("haptic", hand))

    def create_bar(self):
        return 1

    def create_dashboard(self, icon, width):
        return 2

    def create_overlay(self, key, name):
        self.keys = getattr(self, "keys", {})
        self.keys[key] = 10 + len(self.keys)
        return self.keys[key]

    def set_sort_order(self, handle, order):
        pass

    def accept_pointer(self, handle):
        pass

    def place_on_head_at(self, handle, matrix, width):
        self.calls.append(("head_at", handle, matrix))

    def place_absolute(self, handle, matrix, width):
        self.calls.append(("absolute", handle, width))
        self.last_absolute = matrix

    def place_on_hand(self, handle, hand, matrix, width):
        self.calls.append(("hand", handle, hand))
        return True

    def hand_matrices(self):
        return dict(self.aims)

    def aim_matrices(self):                     # 假手柄：指尖方向就是手柄的 -z
        return dict(self.aims)

    def left_eye(self):
        eye = [[1.0, 0.0, 0.0, -0.03], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]]
        return eye, (-1.0, 1.0, -1.0, 1.0)

    def right_eye(self):
        eye, tangents = self.left_eye()
        eye[0][3] = 0.03
        return eye, tangents

    def mirror_view(self, device, right=False):
        self.calls.append(("mirror", device))
        return 77

    def release_mirror(self, view):
        self.calls.append(("release", view))

    def place_on_head(self, handle, width, distance, drop, side=0.0):
        self.calls.append(("place", width, distance, drop))

    def set_alpha(self, handle, alpha):
        pass

    def set_visible(self, handle, visible):
        self.calls.append(("visible", handle, visible))

    def set_texture(self, handle, texture):
        self.calls.append(("texture", handle))

    def set_mouse_scale(self, handle, width, height):
        self.calls.append(("scale", width, height))

    def dashboard_shown(self, handle):
        return self.shown

    def dashboard_open(self):
        return self.open

    def events(self, handle):
        found, self.pending = self.pending, []
        return found

    def show_keyboard(self, handle, text, password, multiline, prompt):
        self.calls.append(("keyboard", text, password))

    def keyboard_text(self):
        return self.typed


class FakeUploader:
    def __init__(self, adapter_index=0):
        self.log: list[str] = []
        self.device = 5

    def make_current(self):
        pass

    def read_view(self, view):
        import numpy as np

        frame = np.zeros((400, 400, 3), np.uint8)
        frame[100:140, 60:340] = 255
        return frame

    def upload(self, key, image):
        assert not image.isNull()
        self.log.append("upload")
        return 11

    def flush(self):
        self.log.append("flush")

    def close(self):
        pass


class Rig:
    def __init__(self, ctx):
        self.ctx = ctx
        self.state = host.READY
        self.now = 100.0
        self.backends: list[FakeBackend] = []

        def make():
            self.backends.append(FakeBackend())
            return self.backends[-1]

        self.vr = VrController(ctx, backend_factory=make, uploader_factory=FakeUploader,
                               server_state=lambda: self.state, clock=lambda: self.now)
        ctx.vr = self.vr

    @property
    def backend(self):
        return self.backends[-1]


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh", vr_enabled=True, nav_shut="",
                                  speaker_view="window", speaker_pin=False,
                                  vr_ocr_enabled=True, vr_speaker_mode="off"))
    ensure_controllers(context)
    ensure_vr(context)
    yield context
    context.vr.close()
    set_language(previous)


@pytest.fixture
def rig(ctx):
    r = Rig(ctx)
    yield r
    r.vr.close()


def test_off_by_default():
    assert Settings().vr_enabled is False


def test_nothing_happens_when_disabled(rig):
    rig.ctx.settings.vr_enabled = False
    rig.vr.start()
    assert not rig.backends and rig.vr.probe.level == WARN


def test_waits_for_steamvr_and_never_launches_it(rig):
    rig.state = host.ABSENT
    rig.vr.start()
    assert not rig.backends
    rig.state = host.READY
    rig.vr.detect()
    assert rig.vr.connected and rig.vr.probe.level == OK
    assert rig.ctx.health.probes["vr"].level == OK


def test_elevated_steamvr_is_reported_not_connected(rig):
    rig.state = host.ELEVATED
    rig.vr.start()
    assert not rig.backends and rig.vr.probe.level == BAD
    assert "管理员" in rig.vr.probe.reason


def test_quit_disconnects_and_waits_until_steamvr_is_gone(rig):
    rig.vr.start()
    rig.backend.quit = True
    rig.vr.frame()
    assert not rig.vr.connected and rig.backend.closed
    rig.vr.detect()                              # vrserver 还没退干净：别马上连回去
    assert len(rig.backends) == 1
    rig.state = host.ABSENT
    rig.vr.detect()
    rig.state = host.READY
    rig.vr.detect()
    assert len(rig.backends) == 2 and rig.vr.connected


def test_repeated_errors_disconnect_then_retry_later(rig):
    rig.vr.start()
    rig.backend.fail = True
    for _ in range(MAX_ERRORS):
        rig.vr.frame()
    assert not rig.vr.connected and rig.vr.probe.level == BAD
    rig.vr.detect()
    assert len(rig.backends) == 1
    rig.now += 60
    rig.vr.detect()
    assert len(rig.backends) == 2


def test_turning_it_off_disconnects(rig):
    rig.vr.start()
    backend = rig.backend
    rig.ctx.settings.vr_enabled = False
    rig.vr.apply()
    assert backend.closed and not rig.vr.connected


def test_ear_gesture_posts_the_main_toggle(rig):
    events: list[str] = []
    rig.ctx.bridge.engine_event.connect(lambda name, _p: events.append(name))
    rig.vr.start()
    rig.backend.hands = {"left": FAR, "right": RIGHT_EAR}
    rig.vr.frame()
    rig.backend.pressed = {"left": False, "right": True}
    rig.now += 1
    rig.vr.frame()
    assert events.count("toggle") == 1
    assert ("haptic", "right") in rig.backend.calls


@pytest.mark.parametrize("why", ["dashboard", "setting"])
def test_gesture_is_ignored(rig, why):
    events: list[str] = []
    rig.ctx.bridge.engine_event.connect(lambda name, _p: events.append(name))
    rig.vr.start()
    if why == "dashboard":
        rig.backend.open = True                  # 仪表盘开着时扳机是用来点界面的
    else:
        rig.ctx.settings.vr_gesture_enabled = False
    rig.backend.hands = {"right": RIGHT_EAR}
    rig.backend.pressed = {"right": True}
    rig.vr.frame()
    assert "toggle" not in events


def test_every_texture_is_flushed_after_submit(rig):
    """SteamVR 的拷贝排在我们的设备上下文里：提交后不冲刷，画面就停在上一张。"""
    rig.vr.start()
    order = rig.vr.uploader.log
    submit = rig.backend.set_texture
    rig.backend.set_texture = lambda handle, texture: (order.append("submit"),
                                                       submit(handle, texture))
    rig.vr.bar.on_state({"phase": "recording", "level": 0.4})
    rig.vr.frame()
    assert order == ["upload", "submit", "flush"]


def test_bar_follows_recording(rig):
    rig.vr.start()
    rig.vr.bar.on_state({"phase": "recording", "level": 0.4, "spectrum": [0.5] * 14})
    rig.vr.bar._on_event("caption", {"stable": "你好", "tentative": "世界"})
    rig.vr.frame()
    assert ("visible", 1, True) in rig.backend.calls
    assert ("texture", 1) in rig.backend.calls
    rig.vr.bar.on_state({"phase": "ready"})
    rig.now += 30
    rig.vr.bar.on_state({"phase": "ready"})
    rig.vr.frame()
    assert ("visible", 1, False) in rig.backend.calls


def test_bar_leaves_after_a_long_silence_like_the_desktop_one(rig):
    """「很久没有新的文字就收起悬浮条」在头显里也算数。"""
    rig.ctx.settings.overlay_autohide, rig.ctx.settings.overlay_autohide_s = True, 30
    bar = rig.vr.bar

    def after(seconds: float) -> bool:
        rig.now += seconds
        bar.on_state({"phase": "recording", "level": 0.2})
        return bar.visible

    assert after(0) and after(29) and not after(2)
    bar._on_event("caption", {"stable": "", "tentative": "你好"})
    assert after(0.1) and after(29)
    bar._on_event("caption", {"stable": "", "tentative": "你好"})     # 杂音让同一句又认了一遍
    assert not after(2)
    bar._on_event("caption", {"stable": "", "tentative": "你好"})
    assert not after(0.1)
    bar._on_event("published", {"src": "a", "dst": "b"})      # 关了实时字幕的人只有这里才出字
    assert after(0.1) and not after(31)
    rig.ctx.settings.overlay_autohide = False
    assert after(0.1) and after(9999)


def test_bar_image_has_transparent_corners(rig):
    rig.vr.bar.on_state({"phase": "recording"})
    image = rig.vr.bar.take_image()
    assert image is not None and image.pixelColor(0, 0).alpha() == 0
    assert image.pixelColor(image.width() // 2, image.height() // 2).alpha() == 255
    assert rig.vr.bar.take_image() is None        # 没变就不重画


def test_bar_respects_its_switch(rig):
    rig.ctx.settings.vr_bar_enabled = False
    rig.vr.bar.on_state({"phase": "recording"})
    assert not rig.vr.bar.visible


# ---------- 主窗口镜像 ----------
@pytest.fixture
def window(qtbot, ctx):
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.resize(1200, 820)
    win.show()
    qtbot.waitExposed(win)
    yield win
    win.allow_close()
    win.close()


def _vr_xy(window, widget, point=None):
    local = point if point is not None else widget.rect().center()
    p = window.mapFromGlobal(widget.mapToGlobal(local))    # 弹层里的控件不是它的子控件
    return float(p.x()), float(window.height() - p.y())


def _click(mirror, window, widget, point=None):
    x, y = _vr_xy(window, widget, point)
    first = mirror.pointer("down", x, y)
    second = mirror.pointer("up", x, y)
    QApplication.processEvents()
    return first or second


def test_enter_and_leave_restore_size(window):
    mirror = WindowMirror(window)
    mirror.enter()
    assert (window.width(), window.height()) == VR_SIZE
    image = mirror.frame()
    assert isinstance(image, QImage) and image.width() == round(VR_SIZE[0] * RENDER_SCALE)
    mirror.leave()
    assert (window.width(), window.height()) == (1200, 820)


def test_click_navigates_sidebar(window):
    mirror = WindowMirror(window)
    mirror.enter()
    _click(mirror, window, window.sidebar.buttons[page_index("vr")])
    assert window.current_page.spec.key == "vr"


def test_click_toggles_a_switch(window, ctx, qtbot):
    window.show_page(page_index("vr"))
    qtbot.wait(20)
    mirror = WindowMirror(window)
    mirror.enter()
    qtbot.wait(20)
    switch = window.current_page.forms[1].widgets["vr_bar_enabled"]
    assert isinstance(switch, QAbstractButton)
    before = ctx.settings.vr_bar_enabled
    _click(mirror, window, switch, switch.rect().center())
    assert ctx.settings.vr_bar_enabled is not before


def test_combo_popup_can_be_picked(window, ctx, qtbot):
    window.show_page(page_index("output"))
    mirror = WindowMirror(window)
    mirror.enter()
    qtbot.wait(20)
    page = window.current_page
    combo = next(f for f in page.forms if "clipboard_mode" in f.widgets).widgets["clipboard_mode"]
    assert isinstance(combo, QComboBox)
    page.scroll_area.ensureWidgetVisible(combo)
    qtbot.wait(20)
    _click(mirror, window, combo)
    popup = QApplication.activePopupWidget()
    assert popup is not None
    qtbot.wait(QApplication.doubleClickInterval() + 50)
    view = combo.view()
    rect = view.visualRect(view.model().index(1, 0))
    _click(mirror, window, view.viewport(), rect.center())
    assert combo.currentIndex() == 1
    assert QApplication.activePopupWidget() is None


def test_window_buttons_are_blocked(window):
    mirror = WindowMirror(window)
    mirror.enter()
    assert _click(mirror, window, window.title_bar.close_button) == BLOCKED
    assert window.isVisible()
    before = window.ctx.tokens.name
    assert _click(mirror, window, window.title_bar.theme_button) != BLOCKED
    assert window.ctx.tokens.name != before


def test_text_fields_ask_for_the_keyboard(window, qtbot):
    window.show_page(page_index("output"))
    mirror = WindowMirror(window)
    mirror.enter()
    qtbot.wait(20)
    form = window.current_page.forms[0]
    host_edit = form.widgets["osc_host"]
    request = _click(mirror, window, host_edit)
    assert isinstance(host_edit, QLineEdit) and isinstance(request, TextRequest)
    assert request.text == "127.0.0.1" and not request.password
    assert apply_text(request, "192.168.1.5")
    assert window.ctx.settings.osc_host == "192.168.1.5"
    port = form.widgets["osc_port"]
    assert isinstance(port, QSpinBox)
    number = TextRequest(port, port.text())
    assert apply_text(number, "9100") and window.ctx.settings.osc_port == 9100
    assert not apply_text(number, "abc")


def test_empty_password_keeps_the_old_one(qtbot):
    edit = QLineEdit("secret")
    qtbot.addWidget(edit)
    edit.setEchoMode(QLineEdit.EchoMode.Password)
    assert apply_text(TextRequest(edit, "", password=True), "")
    assert edit.text() == "secret"


def _scrollable_page(window, qtbot, key):
    window.show_page(page_index(key))
    mirror = WindowMirror(window)
    mirror.enter()
    qtbot.wait(30)
    bar = window.current_page.scroll_area.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(0)
    return mirror, bar


def test_thumbstick_scrolls_the_page_under_the_pointer(window, qtbot):
    mirror, bar = _scrollable_page(window, qtbot, "interpret")
    mirror.pointer("move", 600.0, 300.0)                # 指着卡片里的控件，不是滚动区本身
    mirror.scroll(0.0, -1.0)
    assert bar.value() > 0
    bar.setValue(0)
    for _ in range(100):                                # 很小的增量也要攒起来
        mirror.scroll(0.0, -0.003)
    assert bar.value() > 0


def test_dragging_scrolls_without_clicking(window, qtbot):
    mirror, bar = _scrollable_page(window, qtbot, "interpret")
    switch = window.current_page.tts_card.switch
    before = switch.isChecked()
    x, y = _vr_xy(window, switch)
    mirror.pointer("down", x, y)
    mirror.pointer("move", x, y + 150)                  # SteamVR 的 y 朝上：往上拖
    assert bar.value() > 0
    mirror.pointer("move", x, y)
    assert bar.value() == 0
    assert mirror.pointer("up", x, y) is None
    assert switch.isChecked() == before


def test_favorites_menu_does_not_block_the_frame_loop(window, ctx, qtbot):
    ctx.settings.tts_engine = "fish"
    mirror, _bar = _scrollable_page(window, qtbot, "interpret")
    card = window.current_page.tts_card
    card.reload_choices()
    window.current_page.scroll_area.ensureWidgetVisible(card.favorites.button)
    qtbot.wait(20)
    _click(mirror, window, card.favorites.button)       # 走到这里就说明没卡在 exec() 里
    popup = QApplication.activePopupWidget()
    assert popup is not None
    mirror.frame()
    top_left = window.mapFromGlobal(popup.mapToGlobal(popup.rect().topLeft()))
    bottom_right = window.mapFromGlobal(popup.mapToGlobal(popup.rect().bottomRight()))
    assert window.rect().contains(top_left) and window.rect().contains(bottom_right)
    popup.close()


@pytest.mark.parametrize("fmt", [27, 28, 29])
def test_mirror_formats_include_typeless(fmt):
    assert to_bgr(bytes([1, 2, 3, 4]), 1, 1, 4, fmt).tolist() == [[[3, 2, 1]]]


def test_speaker_window_is_findable_in_the_menu_when_not_listening(rig, ctx):
    ctx.settings.vr_speaker_mode = "world"
    rig.vr.start()
    key = rig.backend.keys
    handle = next(v for k, v in key.items() if "speaker" in k.lower())
    rig.vr.frame()
    assert ("visible", handle, True) not in rig.backend.calls
    rig.backend.open = True
    rig.vr.frame()
    assert ("visible", handle, True) in rig.backend.calls


def _raise_hand_overhead(rig):
    rig.backend.hands = {"left": FAR, "right": (0.0, 1.9, 0.0)}
    rig.backend.pressed = {"left": False, "right": True}
    rig.vr.frame()
    rig.backend.hands = {"left": FAR, "right": FAR}
    rig.backend.pressed = dict(NOTHING)


def _point_at_window(rig, window, widget):
    """让右手柄的射线正好打在 widget 中心。"""
    panel = rig.vr.panel.panel
    point = window.mapFromGlobal(widget.mapToGlobal(widget.rect().center()))
    x = (point.x() / window.width() - 0.5) * panel.width
    y = (0.5 - point.y() / window.height()) * panel.height
    m = panel.matrix
    at = [m[i][3] + m[i][0] * x + m[i][1] * y + m[i][2] * 0.5 for i in range(3)]
    rig.backend.aims = {"left": None, "right": [[1, 0, 0, at[0]], [0, 1, 0, at[1]],
                                                  [0, 0, 1, at[2]]]}


def test_window_can_be_summoned_and_clicked_in_game(rig, window, qtbot):
    rig.ctx.settings.vr_window_overhead = True
    rig.vr.attach(window)
    rig.vr.start()
    _raise_hand_overhead(rig)
    assert rig.vr.panel.is_open and (window.width(), window.height()) == VR_SIZE
    rig.vr.frame()                                        # 叫出它的扳机已经松开
    qtbot.wait(30)
    _point_at_window(rig, window, window.sidebar.buttons[page_index("log")])
    for pressed in (False, True, False):
        rig.backend.pressed = {"left": False, "right": pressed}
        rig.vr.frame()
    assert window.current_page.spec.key == "log"
    rig.backend.open = True                               # 打开 SteamVR 菜单就收掉
    rig.vr.frame()
    assert not rig.vr.panel.is_open and (window.width(), window.height()) == (1200, 820)


def _hands(rig, span, pressed=True):
    rig.backend.hands = {"left": (-span / 2, 1.3, -0.4), "right": (span / 2, 1.3, -0.4)}
    rig.backend.pressed = {"left": pressed, "right": pressed}
    rig.vr.frame()


def test_two_hands_pull_the_window_open_and_fold_it(rig, window, ctx):
    rig.vr.attach(window)
    rig.vr.start()
    _hands(rig, 0.1)
    assert not rig.vr.panel.is_open                       # 只是靠拢扣住，还没拉
    _hands(rig, 0.6)
    _hands(rig, 0.8)
    assert rig.vr.panel.is_open and rig.vr.panel.panel.width == pytest.approx(1.28)
    _hands(rig, 0.8, pressed=False)
    assert rig.vr.panel.is_open and ctx.settings.vr_window_width == pytest.approx(1.28)
    _hands(rig, 0.8)
    _hands(rig, 0.2)
    assert not rig.vr.panel.is_open and window.width() == 1200


@pytest.mark.parametrize("start, end", [(0.4, 0.8), (0.1, 0.18)])
def test_two_hands_ignore_other_motions(rig, window, start, end):
    rig.vr.attach(window)
    rig.vr.start()
    _hands(rig, start)
    _hands(rig, end)
    assert not rig.vr.panel.is_open


def test_pet_shows_in_view_and_keeps_the_last_translation(rig, ctx):
    ctx.settings.vr_pet_enabled = True
    rig.vr.start()
    pet = rig.vr.pet
    ctx.bridge.engine_event.emit("published", {"channel": "mic", "src": "你好", "dst": "hello"})
    rig.vr.frame()
    assert pet.text and ("visible", pet.handle, True) in rig.backend.calls
    ctx.settings.vr_pet_enabled = False
    rig.vr.frame()
    assert ("visible", pet.handle, False) in rig.backend.calls


def test_pointing_at_the_pet_gives_feedback_then_opens_the_window(rig, window, ctx):
    ctx.settings.vr_pet_enabled = True
    rig.vr.attach(window)
    rig.vr.start()
    rig.vr.frame()
    assert not rig.vr.pet.hovered
    s = ctx.settings
    # 站在译译正后方，射线水平打过去
    rig.backend.aims = {"left": None, "right": [[1, 0, 0, s.vr_pet_x],
                                                [0, 1, 0, 1.6 - s.vr_pet_drop],
                                                [0, 0, 1, -0.5]]}
    rig.backend.calls.clear()
    rig.vr.frame()
    rig.vr.frame()
    assert rig.vr.pet.hovered and rig.backend.calls.count(("haptic", "right")) == 1
    assert not rig.vr.panel.is_open
    rig.backend.pressed = {"left": False, "right": True}
    rig.vr.frame()
    assert rig.vr.panel.is_open


def test_dashboard_flow_through_controller(rig, window):
    rig.vr.attach(window)
    rig.vr.start()
    assert ("texture", 2) in rig.backend.calls            # 连上就先放一张
    rig.backend.shown = rig.backend.open = True
    x, y = _vr_xy(window, window.sidebar.buttons[page_index("log")])
    rig.vr.frame()
    assert (window.width(), window.height()) == VR_SIZE
    x, y = _vr_xy(window, window.sidebar.buttons[page_index("log")])
    rig.backend.pending = [("move", x, y), ("down", x, y), ("up", x, y), ("scroll", 0.0, -1.0)]
    rig.vr.frame()
    assert window.current_page.spec.key == "log"
    rig.backend.shown = False
    rig.vr.frame()
    assert (window.width(), window.height()) == (1200, 820)


def test_status_dot_only_when_enabled(window, ctx):
    assert not window.dots["vr"].isHidden()
    ctx.settings.vr_enabled = False
    ctx.save_now()
    assert window.dots["vr"].isHidden()


def test_sidebar_and_status_bar_fit_the_minimum_window(window, qtbot):
    """全部页签加底部状态条：窗口缩到最小时谁也不能被挤出去或压扁。"""
    from lcsay.ui.main_window import MIN_SIZE
    from lcsay.ui.widgets.sidebar import ITEM_HEIGHT

    window.resize(*MIN_SIZE)
    qtbot.wait(30)
    sidebar = window.sidebar
    assert sidebar.minimumSizeHint().height() <= sidebar.height()
    assert sidebar.buttons[-1].geometry().height() == ITEM_HEIGHT
    dot = window.dots["vr"]
    assert dot.geometry().right() <= window.status_bar.width()
    assert window.status_bar.geometry().bottom() <= window.height()


def test_hidden_window_still_updates_while_mirrored(window, qtbot):
    mirror = WindowMirror(window)
    seen: list[dict] = []
    window.current_page.on_state = seen.append      # type: ignore[method-assign]
    window.hide()
    window._on_state({})
    mirror.enter()
    window._on_state({})
    assert len(seen) == 1
    assert not window.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)


# ---------- 额头手势 ----------
def test_forehead_fires_its_own_target():
    g = ZoneEngine()

    def step(now, buttons="", at=BROW):
        events = g.update(DEFAULTS, HEAD, {"right": at}, _pressed(right=buttons), now)
        return [(e.kind, e.action) for e in events if e.kind == FIRE]

    step(0.0)
    assert step(0.1, "trigger") == [] and g.holding("right")
    assert step(0.7, "trigger") == [(FIRE, "ocr")]             # 扣住够半秒才算
    assert step(1.8, "trigger") == []                          # 一直扣着只算一次
    step(1.9)
    step(2.0, "trigger")                                       # 随手扣一下：松开就不算
    assert step(2.2) == [] and not g.holding("right")
    assert step(3.0) == []
    step(3.1, at=RIGHT_EAR)
    assert step(3.2, "trigger", RIGHT_EAR) == [(FIRE, "talk")]


def test_custom_shortcuts_drive_the_app(rig):
    events: list[tuple] = []
    rig.ctx.bridge.engine_event.connect(lambda name, payload: events.append((name, payload)))
    rig.ctx.settings.vr_shortcuts = [
        Shortcut("h", "talk", "hold", "a", pos=(0.0, 0.0, 0.4)).to_dict(),
        Shortcut("s", "speaker", button="b", pos=(0.0, 0.0, 0.4)).to_dict()]
    rig.vr.start()
    rig.backend.hands = {"right": AHEAD}
    for buttons in ({"a"}, set(), {"b"}):
        rig.now += 1
        rig.backend.extra = {"right": buttons}
        rig.vr.frame()
    mine = [e for e in events if e[0] in ("hold_key", "toggle_speaker")]
    assert mine == [("hold_key", {"down": True}), ("hold_key", {"down": False}),
                    ("toggle_speaker", {})]


# ---------- 摆板几何 ----------
EYE = [[1.0, 0.0, 0.0, -0.03], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]]


def _shot(tangents=(-1.0, 1.0, -1.0, 1.0)):
    from lcsay.vr.frame import EyeShot

    return EyeShot.from_poses(HEAD, EYE, tangents)


def test_panel_covers_the_view_frustum():
    panel = _shot((-1.2, 0.8, -1.0, 1.4)).panel(distance=2.0)
    assert panel.width == pytest.approx(4.0)
    assert panel.height == pytest.approx(4.8)
    # 视锥中心偏左（-0.2）、偏下（上 -1.0 下 1.4 → 中心往下 0.2）
    assert panel.matrix[0][3] == pytest.approx(-0.03 - 0.4)
    assert panel.matrix[1][3] == pytest.approx(1.6 - 0.4)
    assert panel.matrix[2][3] == pytest.approx(-2.0)


def test_ray_hits_map_to_image_coordinates():
    panel = _shot().panel()
    eye = (-0.03, 1.6, 0.0)
    assert panel.hit(eye, (0.0, 0.0, -1.0)) == pytest.approx((0.5, 0.5))
    u, v = panel.hit(eye, (-0.5, 0.5, -1.0))          # 往左上：tan = -0.5 / +0.5
    assert (u, v) == pytest.approx((0.25, 0.25))
    assert panel.hit(eye, (0.0, 0.0, 1.0)) is None    # 背对着
    assert panel.hit(eye, (3.0, 0.0, -1.0)) is None   # 出了边


def test_sub_panel_lines_up_with_the_full_one():
    shot = _shot((-1.2, 0.8, -1.0, 1.4))
    full, part = shot.panel(), shot.panel(0.1, 0.2, 0.5, 0.6)
    eye = (-0.03, 1.6, 0.0)
    # 选区中心那个方向：在整块上是 (0.3, 0.4)，在子板上是正中
    tx, ty = -1.2 + 0.3 * 2.0, -1.0 + 0.4 * 2.4
    direction = (tx, -ty, -1.0)
    assert full.hit(eye, direction) == pytest.approx((0.3, 0.4))
    assert part.hit(eye, direction) == pytest.approx((0.5, 0.5))


def test_side_by_side_mirror_is_detected():
    from lcsay.vr.frame import eye_half

    assert eye_half(2000, 1000, 0.9)
    assert not eye_half(1000, 1100, 0.9)


def test_in_front_faces_the_user_upright():
    from lcsay.vr.frame import in_front

    tilted = [[1.0, 0.0, 0.0, 0.0], [0.0, 0.8, 0.6, 1.6], [0.0, -0.6, 0.8, 0.0]]   # 低着头
    m = in_front(tilted, 1.0, 0.2)
    assert [m[r][1] for r in range(3)] == [0.0, 1.0, 0.0]
    assert (m[0][3], m[1][3], m[2][3]) == pytest.approx((0.0, 1.4, -1.0))
    assert m[2][2] == pytest.approx(1.0)                 # 板面朝向人（+z）


# ---------- 纹理读回 ----------
def test_texture_bytes_become_bgr():
    import numpy as np

    from lcsay.ui.vr.d3d import to_bgr

    rgba = bytes([10, 20, 30, 255, 40, 50, 60, 255]) + b"\0" * 8      # 一行两像素 + 对齐
    out = to_bgr(rgba, 2, 1, 16, 28)
    assert out.tolist() == [[[30, 20, 10], [60, 50, 40]]]
    out = to_bgr(rgba, 2, 1, 16, 87)
    assert out.tolist() == [[[10, 20, 30], [40, 50, 60]]]
    half = np.array([[[1.0, 0.0, 0.0, 1.0]]], np.float16).tobytes()
    assert to_bgr(half, 1, 1, 8, 10).tolist() == [[[0, 0, 255]]]


# ---------- 段落位置 ----------
def test_wrapped_lines_keep_their_union_box():
    from lcsay.ocr import Box, join_blocks

    lines = [(Box(10, 10, 300, 30), "This sentence is long and"),
             (Box(10, 34, 200, 54), "wraps here."),
             (Box(10, 90, 120, 110), "Menu")]
    blocks = join_blocks(lines)
    assert [text for _b, text in blocks] == ["This sentence is long and wraps here.", "Menu"]
    first = blocks[0][0]
    assert (first.left, first.top, first.right, first.bottom) == (10, 10, 300, 54)


# ---------- VR 框选翻译 ----------
class FakeEngine:
    def __init__(self):
        from lcsay.router import ChannelRouter

        self.router = ChannelRouter()
        self.fed: list[tuple] = []
        self.frames: list = []

    def ocr_once(self, region=None, frame=None):
        self.frames.append(frame)
        return {"ok": True, "text": "HELLO", "ms": 3,
                "blocks": [{"text": "HELLO", "x": 10, "y": 5, "w": 100, "h": 20}]}

    def feed_sentence(self, sentence, stt_ms=None, channel="mic", meta=None):
        self.fed.append((sentence, channel, dict(meta or {})))


def _aim_at(u, v):
    """手柄指着正前方，打到线框板（2 米远、4×4 米）的 (u, v)。"""
    x, y = (u - 0.5) * 4.0, 1.6 + (0.5 - v) * 4.0
    return [[1.0, 0.0, 0.0, x], [0.0, 1.0, 0.0, y], [0.0, 0.0, 1.0, 0.0]]


def test_vr_ocr_frame_pick_and_paste_back(rig, qtbot, monkeypatch):
    from lcsay.ui.vr import ocr as vr_ocr
    from lcsay.vr.openvr_api import OCR_KEY, RESULT_KEY, TOOL_KEY

    engine = FakeEngine()
    rig.ctx.engine = engine
    rig.vr.start()
    backend, ocr = rig.backend, rig.vr.ocr
    pick, result = backend.keys[OCR_KEY], backend.keys[RESULT_KEY]

    def frame(**changes):
        for key, value in changes.items():
            setattr(backend, key, value)
        rig.now += 0.1
        rig.vr.frame()

    brow = BROW
    frame(hands={"left": FAR, "right": brow})
    frame(pressed={"left": False, "right": True})          # 随手扣一下：不开框
    frame(pressed=dict(NOTHING))
    rig.now += 1.0
    frame()
    assert ocr.state == vr_ocr.IDLE
    frame(pressed={"left": False, "right": True})
    rig.now += 0.5
    frame()                                                # 扣住半秒才开
    assert ocr.state == vr_ocr.PICKING
    assert ("visible", pick, True) in backend.calls
    assert not any(c[0] == "mirror" for c in backend.calls)     # 拖框时不抓图、不定格

    events: list[str] = []
    rig.ctx.bridge.engine_event.connect(lambda name, _p: events.append(name))
    frame(hands={"left": FAR, "right": FAR}, pressed=dict(NOTHING),
          aims={"left": None, "right": _aim_at(0.1, 0.2)})
    frame(pressed={"left": False, "right": True})          # 按下：起点
    frame(aims={"left": None, "right": _aim_at(0.9, 0.4)})
    backend.calls.clear()
    frame(pressed=dict(NOTHING))                           # 松开：先收线框
    assert "toggle" not in events                          # 框选时的扳机不算耳边手势
    assert ocr.state == vr_ocr.CAPTURING and ocr.picking
    assert ("visible", pick, False) in backend.calls
    rig.now += 0.2
    frame()                                                # 线框收掉之后才抓图
    assert ("mirror", 5) in backend.calls and ("release", 77) in backend.calls
    assert ocr.state in (vr_ocr.WORKING, vr_ocr.SHOWING)
    qtbot.waitUntil(lambda: ocr.state == vr_ocr.SHOWING, timeout=3000)
    crop = engine.frames[0]
    # 线框 2 米远、4 米见方；画面 400 像素对应正切 -1..1 —— 选区正好是 0.1..0.9 × 0.2..0.4
    assert crop.shape[:2] == (80, 320)
    assert [b.source for b in ocr.blocks] == ["HELLO"]
    sentence, channel, meta = engine.fed[0]
    assert (sentence, channel, meta) == ("HELLO", "ocr", {"token": "vr1:0"})
    assert ("visible", result, True) not in backend.calls   # 还没译文：露着原文

    _publish(engine, "你好", meta)
    qtbot.waitUntil(lambda: ocr.blocks and ocr.blocks[0].done, timeout=2000)
    assert ocr.blocks[0].translation == "你好"
    tool = backend.keys[TOOL_KEY]
    assert ("visible", tool, True) in backend.calls
    assert ("visible", result, True) in backend.calls
    assert ("visible", pick, False) in backend.calls

    backend.calls.clear()
    rig.now += 2
    frame()                                                # 隔一阵重传一次
    assert ("texture", result) in backend.calls

    frame(hands={"left": FAR, "right": brow}, pressed=dict(NOTHING))
    frame(pressed={"left": False, "right": True})          # 额头前再扣住一次：收掉
    assert ocr.state == vr_ocr.SHOWING
    rig.now += 0.5
    frame()
    assert ocr.state == vr_ocr.IDLE
    assert ("visible", result, False) in backend.calls


def _publish(engine, text, meta):
    """按真引擎的出口发译文：投递时带的字段只有 `_send_chatbox` 认得的那几样。"""
    from lcsay.engine import Engine
    from lcsay.settings import Settings

    real = Engine(lambda: Settings())
    real.router = engine.router
    real._send_chatbox(text, 0.0, channel="ocr", src="HELLO", token=meta.get("token"))


def _press_tool(rig, left_button):
    """右手指着结果下面的按钮扣一次扳机。"""
    ocr, backend = rig.vr.ocr, rig.backend
    panel = ocr._tool
    m = geometry.compose(HEAD, panel.matrix) if ocr._tool_on_head else panel.matrix
    x = -panel.width / 4 if left_button else panel.width / 4
    origin = [m[r][3] + m[r][0] * x + m[r][2] * 0.3 for r in range(3)]
    aim = [[m[r][0], m[r][1], m[r][2], origin[r]] for r in range(3)]
    for pressed in (False, True, False):
        backend.pressed = {"left": False, "right": pressed}
        backend.aims = {"left": None, "right": aim}
        rig.now += 0.1
        rig.vr.frame()


def test_vr_ocr_buttons_switch_view_and_close(rig, qtbot):
    from lcsay.ui.vr import ocr as vr_ocr
    from lcsay.vr.openvr_api import RESULT_KEY, TOOL_KEY

    rig.ctx.engine = engine = FakeEngine()
    rig.vr.start()
    backend, ocr = rig.backend, rig.vr.ocr
    result, tool = backend.keys[RESULT_KEY], backend.keys[TOOL_KEY]
    ocr.begin("right")
    ocr._anchor, ocr._cursor = (0.2, 0.2), (0.6, 0.4)
    ocr._release()
    rig.now += 0.2
    rig.vr.frame()
    qtbot.waitUntil(lambda: ocr.state == vr_ocr.SHOWING, timeout=3000)
    assert ("visible", tool, True) in backend.calls          # 还没译文也能关
    _publish(engine, "你好", engine.fed[0][2])
    qtbot.waitUntil(lambda: ocr.blocks[0].done, timeout=2000)

    backend.calls.clear()
    _press_tool(rig, left_button=True)                       # 换成浮窗
    assert rig.ctx.settings.vr_ocr_view == "panel" and ocr.state == vr_ocr.SHOWING
    assert ("absolute", result, vr_ocr.PANEL_WIDTH_M) in backend.calls
    rig.ctx.settings.vr_ocr_panel_follow = True              # 设置页里改成跟头
    backend.calls.clear()
    rig.vr.frame()
    assert any(c[0] == "head_at" and c[1] == result for c in backend.calls)
    _press_tool(rig, left_button=True)                       # 换回贴原文
    assert rig.ctx.settings.vr_ocr_view == "overlay"
    _press_tool(rig, left_button=False)                      # 关闭
    assert ocr.state == vr_ocr.IDLE
    assert ("visible", result, False) in backend.calls and ("visible", tool, False) in backend.calls


def test_floating_list_shows_source_and_translation():
    from lcsay.ui.vr.ocr import PANEL_PIXELS, Block, paint_list

    short = paint_list([Block(0, 0, 1, 1, "Hello", "你好", True)])
    long = paint_list([Block(0, 0, 1, 1, "word " * 40, "字" * 60, True) for _ in range(12)])
    assert short.width() == PANEL_PIXELS[0] and short.height() < long.height() <= PANEL_PIXELS[1]


def test_stale_translation_is_ignored(rig, qtbot):
    from lcsay.ui.vr import ocr as vr_ocr

    rig.vr.start()
    ocr = rig.vr.ocr
    ocr.state = vr_ocr.SHOWING
    ocr.blocks = [vr_ocr.Block(0, 0, 1, 1, "A")]
    ocr.token = 5
    ocr._on_pin_text("旧", {"token": "vr4:0"})
    ocr._on_pin_text("桌面框选的", {"token": 5})
    assert not ocr.blocks[0].done
    ocr._draw_result = lambda: None              # 这里没摆结果板，只看收没收
    ocr._on_pin_text("新", {"token": "vr5:0"})
    assert ocr.blocks[0].done


def test_result_image_paints_blocks_in_place():
    from lcsay.ui.vr.ocr import Block, paint_result

    image = paint_result([Block(0.5, 0.5, 0.4, 0.2, "src", "译文", True)], 400, 200)
    assert image.pixelColor(10, 10).alpha() == 0                 # 选区里没字的地方是透明的
    assert image.pixelColor(300, 120).alpha() > 200
    waiting = paint_result([Block(0.5, 0.5, 0.4, 0.2, "src")], 400, 200)
    assert waiting.pixelColor(300, 120).alpha() == 0             # 没译好：露着原文


def test_block_colors_follow_the_original():
    import numpy as np

    from lcsay.ui.vr.ocr import Block, block_colors

    frame = np.full((100, 200, 3), (60, 70, 80), np.uint8)       # BGR
    frame[45:55, 40:160:3] = (230, 240, 250)
    bg, fg = block_colors(frame, Block(0.2, 0.45, 0.6, 0.1, "src"))
    assert bg == (80, 70, 60) and fg == (250, 240, 230)


def _eye_view(plane, offset, size=1600):
    """正对着一面满是花纹的墙，眼睛横移 `offset` 米看到的灰度图（正切 -1..1）。"""
    import numpy as np

    a, b, c = plane
    texture = np.random.default_rng(1).random((600, 600)) * 255   # 墙上的花纹
    ty, tx = np.mgrid[0:size, 0:size]
    tx = (tx + 0.5) / size * 2 - 1
    ty = 1 - (ty + 0.5) / size * 2
    # 从 (offset,0,0) 沿 (tx,ty,-1) 打到平面 a·X + b·Y + c·depth = 1 上
    deep = (1 - a * offset) / (a * tx + b * ty + c)
    xs, ys = offset + deep * tx, deep * ty
    gx, gy = (xs * 60) % 599, (ys * 60) % 599
    ix, iy = gx.astype(int), gy.astype(int)
    fx, fy = gx - ix, gy - iy
    top = texture[iy, ix] * (1 - fx) + texture[iy, ix + 1] * fx
    low = texture[iy + 1, ix] * (1 - fx) + texture[iy + 1, ix + 1] * fx
    return (top * (1 - fy) + low * fy).astype(np.float32)


@pytest.mark.parametrize("plane", [(0.0, 0.0, 0.5), (0.12, 0.0, 0.4), (0.0, -0.1, 0.35)])
def test_wall_is_located_from_the_two_eyes(plane):
    from lcsay.vr import depth

    left, right = _eye_view(plane, 0.0), _eye_view(plane, 0.063)
    boxes = [(320, y, 1280, y + 100) for y in (400, 720, 1040)]
    samples = depth.sample_depths(left, right, (-1.0, 1.0, -1.0, 1.0), boxes, 0.063)
    assert depth.fit_plane(samples) == pytest.approx(plane, abs=0.04)


def test_texts_on_different_walls_are_split():
    """左边一块近的、右边一块远的：各算各的，没比对上的跟着最近的那段。"""
    from lcsay.vr import depth

    near, far = 1 / 1.2, 1 / 4.0
    spots = (0.0, 0.1, 0.2, 0.3)
    left = [[(tx - 0.6, ty, near) for tx in spots] for ty in (0.2, 0.0)]
    right = [[(tx + 0.3, ty, far) for tx in spots] for ty in (0.2, 0.0)]
    centers = [(100.0, 100.0), (100.0, 200.0), (500.0, 100.0), (500.0, 200.0), (520.0, 260.0)]
    planes, owners = depth.split_planes([*left, *right, []], centers)
    assert len(planes) == 2 and owners[0] == owners[1] != owners[2] == owners[3] == owners[4]
    assert planes[owners[0]] == pytest.approx((0.0, 0.0, near), abs=0.01)
    assert planes[owners[2]] == pytest.approx((0.0, 0.0, far), abs=0.01)


def test_one_slanted_wall_stays_whole():
    from lcsay.vr import depth

    a, b, c = 0.15, -0.05, 0.4
    boxes = [[(tx + dx, ty, a * (tx + dx) + b * ty + c) for dx in (0.0, 0.1, 0.2)]
             for tx in (-0.6, 0.3) for ty in (-0.4, 0.0, 0.4)]
    planes, owners = depth.split_planes(boxes, [(0.0, 0.0)] * 6)
    assert owners == [0] * 6 and planes[0] == pytest.approx((a, b, c), abs=1e-3)
    assert depth.split_planes([[], []], [(0.0, 0.0)] * 2) == ([], [-1, -1])


def _home(x, y, w, h, text="译文", quad=None):
    from lcsay.ui.vr import ocr as vr_ocr

    return vr_ocr.home_card(vr_ocr.Block(x, y, w, h, "src", text, True, quad=quad), 800, 600, None)


def test_long_translations_do_not_cover_each_other(qtbot):
    from PySide6.QtGui import QImage, QPainter

    from lcsay.ui.vr import ocr as vr_ocr

    text = "这是一段比原文长得多的译文，原来那点地方无论如何也写不下它"
    image = QImage(800, 600, QImage.Format.Format_RGBA8888)
    painter = QPainter(image)
    homes = [_home(0.3, 0.4 + i * 0.05, 0.12, 0.03, text) for i in range(3)]
    cards = [vr_ocr.fit_card(painter, home, 12) for home in homes]
    painter.end()
    assert cards[0].h > homes[0].h and cards[0].cx == homes[0].cx    # 以原文为中心放大
    assert vr_ocr._overlap(cards[0], cards[1]) is not None
    vr_ocr.spread_cards(cards, 800, 600)
    assert all(vr_ocr._overlap(a, b) is None for i, a in enumerate(cards) for b in cards[i + 1:])
    assert [c.cy for c in cards] == sorted(c.cy for c in cards)
    assert all(c.pad <= c.cy - c.h / 2 and c.cy + c.h / 2 <= 600 for c in cards)


def test_vertical_strip_is_widened(qtbot):
    from PySide6.QtGui import QImage, QPainter

    from lcsay.ui.vr import ocr as vr_ocr

    image = QImage(800, 600, QImage.Format.Format_RGBA8888)     # 要留着：先于画笔回收会崩
    painter = QPainter(image)
    home = _home(0.5, 0.2, 0.03, 0.4, "竖着的招牌翻译出来是横着写的一句话，字数也比原来多")
    card = vr_ocr.fit_card(painter, home, 12)
    painter.end()
    assert home.w * 1.5 < card.w <= home.h and (card.cx, card.cy) == (home.cx, home.cy)


def test_slanted_source_gets_slanted_translation():
    turn = math.radians(20)
    cos, sin = math.cos(turn), math.sin(turn)
    quad = tuple(((400 + s * cos - t * sin) / 800, (300 + s * sin + t * cos) / 600)
                 for s, t in ((-150, -15), (150, -15), (150, 15), (-150, 15)))
    card = _home(0.3, 0.3, 0.4, 0.4, quad=quad)
    assert math.degrees(card.angle) == pytest.approx(20)
    assert (card.w, card.h, card.cx, card.cy) == pytest.approx((300, 30, 400, 300))


def test_each_wall_gets_its_own_board(rig):
    from lcsay.ui.vr import ocr as vr_ocr
    from lcsay.vr.openvr_api import RESULT_KEY

    rig.vr.start()
    backend, ocr = rig.backend, rig.vr.ocr
    eye, tangents = backend.left_eye()
    ocr._shot = geometry.EyeShot.from_poses(HEAD, eye, tangents)
    ocr._corners = [(0.2, 0.2), (0.8, 0.2), (0.8, 0.8), (0.2, 0.8)]
    ocr._source_size, ocr.state = (600, 600), vr_ocr.SHOWING
    ocr.blocks = [vr_ocr.Block(0.1, 0.1, 0.2, 0.05, "a", "近", True),
                  vr_ocr.Block(0.6, 0.6, 0.2, 0.05, "b", "远")]
    ocr._planes, ocr._owners = [(0.0, 0.0, 1.0), (0.0, 0.0, 0.25)], [0, 1]
    ocr._layout()
    first, second = backend.keys[RESULT_KEY], backend.keys[f"{RESULT_KEY}1"]
    assert [round(HEAD[2][3] - b.matrix[2][3], 2) for b in ocr._boards] == [1.0, 4.0]
    assert ("visible", first, True) in backend.calls
    assert ("visible", second, True) not in backend.calls      # 远的还没译好：露着原文
    ocr.blocks[1].done, ocr.blocks[1].translation = True, "远"
    ocr._draw_result()
    assert ("visible", second, True) in backend.calls
    backend.calls.clear()
    ocr._reset()
    assert {("visible", first, False), ("visible", second, False)} <= set(backend.calls)


def test_surface_panel_sits_on_the_wall():
    eye = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 1.6], [0.0, 0.0, 1.0, 0.0]]
    shot = geometry.EyeShot.from_poses(eye, geometry.offset(), (-1.0, 1.0, -1.0, 1.0))
    corners = [(0.4, 0.4), (0.6, 0.4), (0.6, 0.6), (0.4, 0.6)]
    panel, uv = geometry.surface_panel(shot, (0.0, 0.0, 1 / 3), corners)
    assert [row[3] for row in panel.matrix] == pytest.approx([0.0, 1.6, -3.0])
    assert (panel.width, panel.height) == pytest.approx((1.2, 1.2))
    assert uv[0] == pytest.approx((0.0, 0.0)) and uv[2] == pytest.approx((1.0, 1.0))
    # 斜墙：右边更远，板跟着转过去
    slanted, _ = geometry.surface_panel(shot, (-0.15, 0.0, 0.5), corners)
    assert slanted.matrix[2][0] < -0.1
    # 歪着头 20 度看同一面墙：板的横轴仍是水平的
    c, s = math.cos(math.radians(20)), math.sin(math.radians(20))
    rolled = [[c, -s, 0.0, 0.0], [s, c, 0.0, 1.6], [0.0, 0.0, 1.0, 0.0]]
    tilted = geometry.EyeShot.from_poses(rolled, geometry.offset(), (-1.0, 1.0, -1.0, 1.0))
    level, _ = geometry.surface_panel(tilted, (0.0, 0.0, 1 / 3), corners)
    assert [row[0] for row in level.matrix] == pytest.approx([1.0, 0.0, 0.0])
    assert geometry.surface_panel(shot, (0.0, 0.0, 0.0), corners) is None


# ---------- VR 扬声器窗口 ----------
@pytest.mark.parametrize("mode, placed", [("wrist", "hand"), ("head", "place"),
                                          ("world", "absolute"), ("body", "absolute")])
def test_speaker_panel_modes(rig, monkeypatch, mode, placed):
    from lcsay.vr.openvr_api import SPEAKER_KEY

    rig.ctx.settings.vr_speaker_mode = mode
    monkeypatch.setattr(rig.ctx.speaker, "active", lambda: True)
    rig.vr.start()
    backend = rig.backend
    handle = backend.keys[SPEAKER_KEY]
    rig.vr.frame()
    assert any(call[0] == placed for call in backend.calls)
    assert ("texture", handle) in backend.calls
    assert ("visible", handle, True) in backend.calls
    rig.ctx.bridge.post("speaker_caption", {"stable": "hello", "tentative": "", "final": True,
                                            "line": 1})
    backend.calls.clear()
    rig.now += 1
    rig.vr.frame()
    assert ("texture", handle) in backend.calls
    rig.ctx.settings.vr_speaker_mode = "off"
    rig.vr.apply()
    rig.vr.frame()
    assert ("visible", handle, False) in backend.calls


def test_speaker_panel_hidden_while_not_listening(rig, monkeypatch):
    from lcsay.vr.openvr_api import SPEAKER_KEY

    rig.ctx.settings.vr_speaker_mode = "head"
    monkeypatch.setattr(rig.ctx.speaker, "active", lambda: False)
    rig.vr.start()
    rig.vr.frame()
    assert ("visible", rig.backend.keys[SPEAKER_KEY], True) not in rig.backend.calls


def test_speaker_panel_drag_is_remembered(rig, monkeypatch):
    """菜单开着时用右手激光按住窗口拖：窗口跟手走，松手记住相对头的位置。"""
    rig.ctx.settings.vr_speaker_mode = "head"
    monkeypatch.setattr(rig.ctx.speaker, "active", lambda: True)
    rig.vr.start()
    backend, panel = rig.backend, rig.vr.speaker
    # 假的头在 (0, 1.6, 0) 附近、朝 -z；右手在窗口正后方指着它
    hmd, _ = backend.poses()
    target = geometry.compose(hmd, panel._offset("head"))
    hand = [[1.0, 0.0, 0.0, target[0][3]], [0.0, 1.0, 0.0, target[1][3]],
            [0.0, 0.0, 1.0, target[2][3] + 0.5]]
    backend.aims = {"left": None, "right": hand}
    backend.open = True
    panel.step()
    backend.pending = [("down", 0.0, 0.0)]
    panel.step()
    moved = [list(row) for row in hand]
    moved[0][3] -= 0.4                                    # 手往左挪 40 厘米
    backend.aims["right"] = moved
    panel.step()
    assert backend.last_absolute[0][3] == pytest.approx(target[0][3] - 0.4)
    backend.pending = [("up", 0.0, 0.0)]
    backend.calls.clear()
    panel.step()
    saved = rig.ctx.settings.vr_speaker_pose["head"]
    assert saved[3] == pytest.approx(panel._offset("head")[0][3])
    panel.step()
    assert any(call[0] == "head_at" for call in backend.calls)
    panel.reset_pose()
    assert rig.ctx.settings.vr_speaker_pose == {}


def test_body_mode_ignores_pitch_and_small_turns(rig, monkeypatch):
    rig.ctx.settings.vr_speaker_mode = "body"
    monkeypatch.setattr(rig.ctx.speaker, "active", lambda: True)
    rig.vr.start()
    backend, panel = rig.backend, rig.vr.speaker
    head = {"m": geometry.yaw_frame((0.0, 1.6, 0.0), 0.0)}
    monkeypatch.setattr(backend, "poses", lambda: (head["m"], backend.hands))

    def look(yaw_deg: float, pitch_deg: float = 0.0, steps: int = 40) -> list[list[float]]:
        a = math.radians(pitch_deg)
        pitch = [[1.0, 0.0, 0.0, 0.0], [0.0, math.cos(a), -math.sin(a), 0.0],
                 [0.0, math.sin(a), math.cos(a), 0.0]]
        head["m"] = geometry.compose(
            geometry.yaw_frame((0.0, 1.6, 0.0), math.radians(yaw_deg)), pitch)
        for _ in range(steps):
            rig.now += 0.05
            panel.step()
        return [list(row) for row in backend.last_absolute]

    start = look(0)
    assert look(0, pitch_deg=-50) == start                 # 低头不动
    assert look(20) == start                               # 瞥一眼不动
    turned = look(90)
    assert turned[0][3] > start[0][3] + 0.5                # 转过身，窗口跟到右边去了



def test_fallback_aim_points_down_from_the_raw_controller():
    """拿不到指尖姿态时：原始朝向下压 FALLBACK_TILT_DEG 度。"""
    from lcsay.vr.openvr_api import FALLBACK_TILT_DEG

    origin, direction = geometry.pointer_ray(
        geometry.pitched(geometry.offset(1.0, 2.0, 3.0), FALLBACK_TILT_DEG))
    assert origin == (1.0, 2.0, 3.0)
    tilt = math.radians(FALLBACK_TILT_DEG)
    assert direction == pytest.approx((0.0, -math.sin(tilt), -math.cos(tilt)))


def test_speaker_panel_previews_after_the_position_changes(rig, monkeypatch):
    """没在听时换了显示位置，也先亮几秒让人看到它在哪。"""
    from lcsay.ui.vr.speaker import PREVIEW_S

    monkeypatch.setattr(rig.ctx.speaker, "active", lambda: False)
    rig.vr.start()
    panel = rig.vr.speaker
    now = [100.0]
    panel.clock = lambda: now[0]
    panel.step()
    assert not panel._shown
    rig.ctx.settings.vr_speaker_mode = "head"
    panel.apply()
    panel.step()
    assert panel._shown
    now[0] += PREVIEW_S + 1
    panel.step()
    assert not panel._shown


def test_aim_trim_tilts_up_and_to_the_right():
    ray = geometry.pointer_ray(geometry.trimmed(geometry.offset(), 10.0, 5.0))[1]
    assert ray[0] > 0 and ray[1] > 0 and ray[2] < -0.9
    assert math.degrees(math.asin(ray[1])) == pytest.approx(10.0, abs=0.01)


def test_level_removes_roll_only():
    a = math.radians(20)
    rolled = [[math.cos(a), -math.sin(a), 0.0, 1.0], [math.sin(a), math.cos(a), 0.0, 2.0],
              [0.0, 0.0, 1.0, 3.0]]
    flat = geometry.level(rolled)
    for got, want in zip(flat, geometry.offset(1.0, 2.0, 3.0), strict=True):
        assert got == pytest.approx(want)


def test_old_pet_defaults_move_to_the_new_ones():
    old = Settings(vr_pet_size=0.12, vr_pet_x=-0.3, vr_pet_drop=0.22)
    old.normalize()
    assert (old.vr_pet_size, old.vr_pet_x, old.vr_pet_drop) == (0.25, 0.45, 0.2)
    tuned = Settings(vr_pet_size=0.12, vr_pet_x=-0.5, vr_pet_drop=0.22)    # 自己调过的不动
    tuned.normalize()
    assert (tuned.vr_pet_size, tuned.vr_pet_x) == (0.12, -0.5)


def test_overlapping_zones_the_earlier_one_wins():
    from lcsay.vr import shortcuts
    from lcsay.vr.gesture import FIRE, ZoneEngine

    hmd = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]]
    wide = shortcuts.Shortcut("a", "talk", pos=(0.0, 0.0, 0.0), size=(0.3, 0.3, 0.3))
    near = shortcuts.Shortcut("b", "clear", pos=(0.15, 0.0, 0.0), size=(0.1, 0.1, 0.1))
    for order, expected in (([wide, near], "talk"), ([near, wide], "clear")):
        engine = ZoneEngine()
        hands = {"right": (0.15, 0.0, 0.0)}
        engine.update(order, hmd, hands, {}, 0.0)
        events = engine.update(order, hmd, hands, {"right": {"trigger"}}, 1.0)
        assert [e.action for e in events if e.kind == FIRE] == [expected]


def test_vr_defaults_ocr_off_and_speaker_window_lower_right():
    s = Settings()
    assert s.vr_ocr_enabled is False
    assert s.vr_speaker_mode == "head"
