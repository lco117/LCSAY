"""SteamVR 叠加层：手势判定、检测与连接状态机、悬浮条、主窗口镜像。全部用假后端，不要头显。"""

from __future__ import annotations

import json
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
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.main_window import MainWindow
from lcsay.ui.pages import page_index
from lcsay.ui.vr.controller import MAX_ERRORS, VrController
from lcsay.ui.vr.mirror import (
    BLOCKED,
    RENDER_SCALE,
    VR_SIZE,
    TextRequest,
    WindowMirror,
    apply_text,
)
from lcsay.vr import host
from lcsay.vr.gesture import ENTER, FIRE, EarGesture, ear_positions
from lcsay.vr.openvr_api import HAPTIC_ACTION, TRIGGER_ACTION

#: 站立、面朝 -z、头在 1.6 m 高
HEAD = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 1.6], [0.0, 0.0, 1.0, 0.0]]
RIGHT_EAR = ear_positions(HEAD)[1]
FAR = (0.3, 1.0, -0.3)
NOTHING = {"left": False, "right": False}


def _kinds(events):
    return [(e.kind, e.hand) for e in events]


# ---------- 手势 ----------
def test_gesture_needs_hand_at_ear():
    g = EarGesture()
    assert g.update(HEAD, {"right": FAR}, {"right": True}, 0.0) == []


def test_gesture_enter_then_fire_once_per_press():
    g = EarGesture()
    assert _kinds(g.update(HEAD, {"right": RIGHT_EAR}, NOTHING, 0.0)) == [(ENTER, "right")]
    assert _kinds(g.update(HEAD, {"right": RIGHT_EAR}, {"right": True}, 0.1)) == [(FIRE, "right")]
    assert g.update(HEAD, {"right": RIGHT_EAR}, {"right": True}, 2.0) == []    # 一直扣着
    g.update(HEAD, {"right": RIGHT_EAR}, NOTHING, 2.1)
    assert _kinds(g.update(HEAD, {"right": RIGHT_EAR}, {"right": True}, 2.2)) == [(FIRE, "right")]


def test_gesture_trigger_held_before_raising_does_not_fire():
    g = EarGesture()
    g.update(HEAD, {"left": FAR}, {"left": True}, 0.0)
    assert _kinds(g.update(HEAD, {"left": ear_positions(HEAD)[0]}, {"left": True}, 0.1)) == [
        (ENTER, "left")]


def test_gesture_cooldown_and_hysteresis():
    g = EarGesture(radius=0.2)
    ear = RIGHT_EAR
    g.update(HEAD, {"right": ear}, {"right": True}, 0.0)
    g.update(HEAD, {"right": ear}, NOTHING, 0.1)
    assert g.update(HEAD, {"right": ear}, {"right": True}, 0.2) == []          # 冷却中
    edge = (ear[0] + 0.23, ear[1], ear[2])                     # 圈外但没超过离开半径
    g.update(HEAD, {"right": edge}, NOTHING, 2.0)
    assert g.near["right"]
    g.update(HEAD, {"right": (ear[0] + 0.5, ear[1], ear[2])}, NOTHING, 2.1)
    assert not g.near["right"]


def test_gesture_follows_head_rotation():
    turned = [[-1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 1.6], [0.0, 0.0, -1.0, 0.0]]  # 转身
    g = EarGesture(radius=0.12)
    assert g.update(turned, {"right": RIGHT_EAR}, NOTHING, 0.0) == []
    assert g.update(turned, {"right": ear_positions(turned)[1]}, NOTHING, 0.1)


def test_gesture_without_tracking():
    g = EarGesture()
    assert g.update(None, {"right": RIGHT_EAR}, {"right": True}, 0.0) == []
    assert g.update(HEAD, {"right": None}, {"right": True}, 1.0) == []


# ---------- 检测与清单 ----------
def test_find_server():
    assert host.find_server({1: "steam.exe", 7: "vrserver.exe"}) == 7
    assert host.find_server({1: "steam.exe"}) is None


@pytest.mark.parametrize(("pid", "mine", "theirs", "expected"), [
    (None, False, None, host.ABSENT), (5, False, True, host.ELEVATED),
    (5, True, True, host.READY), (5, False, False, host.READY), (5, False, None, host.READY)])
def test_server_state(monkeypatch, pid, mine, theirs, expected):
    monkeypatch.setattr(host, "find_server", lambda: pid)
    monkeypatch.setattr(host, "self_elevated", lambda: mine)
    monkeypatch.setattr(host, "is_elevated", lambda _pid: theirs)
    assert host.server_state() == expected


def test_action_manifest_and_bindings_are_consistent():
    manifest = json.loads(asset_path("vr/actions.json").read_text(encoding="utf-8"))
    names = {a["name"] for a in manifest["actions"]}
    assert names == {TRIGGER_ACTION, HAPTIC_ACTION}
    types = {b["controller_type"] for b in manifest["default_bindings"]}
    assert {"pico_controller", "oculus_touch"} <= types
    folder = Path(asset_path("vr/actions.json")).parent
    for entry in manifest["default_bindings"]:
        binding = json.loads((folder / entry["binding_url"]).read_text(encoding="utf-8"))
        assert binding["controller_type"] == entry["controller_type"]
        body = binding["bindings"]["/actions/lcsay"]
        assert {s["path"] for s in body["sources"]} == {
            "/user/hand/left/input/trigger", "/user/hand/right/input/trigger"}
        assert all(h["output"] == HAPTIC_ACTION for h in body["haptics"])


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
        self.typed = ""
        self.fail = False
        self.closed = False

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

    def triggers(self):
        return self.pressed

    def haptic(self, hand, seconds, strength):
        self.calls.append(("haptic", hand))

    def create_bar(self):
        return 1

    def create_dashboard(self, icon, width):
        return 2

    def place_on_head(self, handle, width, distance, drop):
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
    context = AppContext(Settings(theme="dark", ui_lang="zh", vr_enabled=True,
                                  speaker_pin=False))
    ensure_controllers(context)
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
    combo = page.forms[1].widgets["clipboard_mode"]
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
    """十一个页签加底部状态条：窗口缩到最小时谁也不能被挤出去或压扁。"""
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
