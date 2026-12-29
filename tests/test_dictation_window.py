"""边说边粘贴时的悬浮条：能拖能点、不抢焦点、和平时那条不同时出来、和设置页互相跟着变。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.dictation_window import BAR_H, DictationController
from lcsay.ui.overlay_bar import SIZES, OverlayDriver
from lcsay.ui.widgets.segment_row import SegmentRow


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh"))
    ensure_controllers(context)
    yield context
    context.closing = True
    set_language(previous)


@pytest.fixture
def control(ctx):
    ctx.now = 100.0
    out = DictationController(ctx, clock=lambda: ctx.now)
    out.start()
    yield out
    out.close()


def test_it_follows_the_paste_switch_and_the_overlay_switch(ctx, control):
    assert control.window is None
    control.set_paste(True)
    assert control.window is not None and control.window.isVisible()
    ctx.settings.overlay_enabled = False
    ctx.settings_changed.emit("overlay_enabled")
    assert control.window is None and ctx.settings.dictation_paste
    ctx.settings.overlay_enabled = True
    ctx.settings_changed.emit("overlay_enabled")
    control.window.cross.click()
    assert control.window is None and not ctx.settings.dictation_paste


def test_waits_for_startup_and_stays_gone_after_quitting(ctx):
    ctx.settings.dictation_paste = True
    control = DictationController(ctx)
    ctx.saved.emit()
    assert control.window is None
    control.start()
    assert control.window is not None
    control.close()
    ctx.saved.emit()                                # 退出时还会存一次盘
    assert control.window is None


@pytest.mark.parametrize("unattended", [True, False])
def test_closing_stops_only_a_recording_nobody_else_stops(ctx, control, unattended):
    posted: list[str] = []
    ctx.bridge.engine_event.connect(lambda name, _data: posted.append(name))
    ctx.engine = SimpleNamespace(unattended=unattended)
    control.set_paste(True)
    control.set_paste(False)
    assert posted == (["toggle"] if unattended else [])


def test_window_never_takes_the_focus(ctx, control):
    control.set_paste(True)
    flag = Qt.WindowType.WindowDoesNotAcceptFocus
    assert control.window.windowFlags() & flag == flag


def test_panel_and_settings_stay_in_step(ctx, control):
    control.set_paste(True)
    window = control.window
    window.gear.click()
    assert not window.panel.isHidden()
    assert all(w.isHidden() for w in window.stop_widgets) and window.stop_widgets
    window.form.widgets["dictation_autostop"].setChecked(True)
    assert ctx.settings.dictation_autostop
    assert not any(w.isHidden() for w in window.stop_widgets)
    window.stop_picker.segments.buttons["60"].click()
    assert ctx.settings.dictation_autostop_s == 60
    ctx.settings.dictation_autostop_s = 45          # 设置页里填的，落在「自定义」
    ctx.settings_changed.emit("dictation_autostop_s")
    picker = window.stop_picker
    assert picker.segments.buttons["custom"].isChecked() and not picker.own.isHidden()
    picker.more.click()
    assert ctx.settings.dictation_autostop_s == 50 and "50" in picker.amount.text()
    ctx.settings.dictation_autostop_s = 2
    ctx.settings_changed.emit("dictation_autostop_s")
    picker.less.click()                             # 十秒以内一秒一档，最小 1
    assert ctx.settings.dictation_autostop_s == 1 and not picker.less.isEnabled()
    ctx.settings.dictation_autostop_s = 30
    ctx.settings_changed.emit("dictation_autostop_s")
    assert picker.segments.buttons["30"].isChecked() and picker.own.isHidden()
    picker.segments.buttons["custom"].click()       # 数字先不变，把调的那一格露出来
    assert ctx.settings.dictation_autostop_s == 30 and not picker.own.isHidden()


def test_everything_about_dictation_is_in_the_panel(ctx, control):
    """齿轮下面直接就是全部相关的设置，不再跳去设置页。"""
    control.set_paste(True)
    window = control.window
    window.show_panel(True)
    window.form.widgets["dictation_same_window"].setChecked(True)
    assert ctx.settings.dictation_same_window
    window.looks["overlay_size"].buttons["large"].click()
    assert ctx.settings.overlay_size == "large" and window.width() == SIZES["large"]["w"]
    window.looks["overlay_theme"].buttons["light"].click()
    assert window.line.tokens.name == "light"
    ctx.settings.overlay_size = "small"                 # 设置页里改的，这里跟着变
    ctx.settings_changed.emit("overlay_size")
    assert window.looks["overlay_size"].buttons["small"].isChecked()
    assert "N" in window.hotkey.text()


def test_panel_opens_upwards_near_the_bottom_without_moving_the_bar(ctx, control):
    control.set_paste(True)
    window = control.window
    area = QGuiApplication.primaryScreen().availableGeometry()
    window.origin = QPoint(area.left() + 20, area.bottom() - BAR_H)
    window.show_panel(True)
    assert window.y() + window.height() == window.origin.y() + BAR_H
    window.origin = QPoint(area.left() + 20, area.top() + 10)
    window.place()
    assert window.pos() == window.origin
    window.show_panel(False)
    assert window.height() == BAR_H


def test_size_theme_and_opacity_come_from_the_overlay_settings(ctx, control):
    control.set_paste(True)
    window = control.window
    ctx.settings.overlay_size, ctx.settings.overlay_theme = "large", "light"
    ctx.saved.emit()
    assert control.window is window and window.width() == SIZES["large"]["w"]
    assert window.line.tokens.name == "light"


def test_position_is_remembered(ctx, control):
    control.set_paste(True)
    area = QGuiApplication.primaryScreen().availableGeometry()
    spot = QPoint(area.left() + 30, area.top() + 40)
    control.window.moved.emit(spot)
    control.set_paste(False)
    control.set_paste(True)
    assert control.window.origin == spot
    ctx.settings.dictation_x, ctx.settings.dictation_y = 19000, 19000     # 那块屏幕拔了
    control.set_paste(False)
    control.set_paste(True)
    assert area.contains(control.window.origin)


def test_shows_speech_then_goes_back_to_the_hint(ctx, control):
    control.set_paste(True)
    line = control.window.line
    control._on_state({"phase": "ready"})
    assert line.caption == ("", "") and "麦克风" in line.status
    control._on_state({"phase": "recording"})
    ctx.bridge.post("caption", {"stable": "今天", "tentative": "天气"})
    assert line.caption == ("今天", "天气") and control.window.mic.property("on")
    control._on_state({"phase": "ready"})
    assert line.caption == ("今天", "天气") and not control.window.mic.property("on")
    ctx.now += 10
    control._on_state({"phase": "ready"})
    assert line.caption == ("", "")
    ctx.bridge.post("error", {"message": "麦克风打不开"})
    assert line.caption[0] == "麦克风打不开"


def test_only_one_of_the_two_shows(ctx, control):
    driver = OverlayDriver(ctx, on_open_settings=lambda: None)
    try:
        driver.on_state({"phase": "recording", "level": 0.1})
        assert driver.bar.visible
        control.set_paste(True)
        driver.on_state({"phase": "recording", "level": 0.1})
        assert not driver.bar.visible
        ctx.bridge.post("caption", {"stable": "你好", "tentative": ""})
        assert not driver.bar.visible
        control.set_paste(False)
        driver.on_state({"phase": "recording", "level": 0.1})
        assert driver.bar.visible
    finally:
        driver.close()


def test_segment_row_can_show_nothing_picked(qtbot):
    row = SegmentRow([("a", "A"), ("b", "B")])
    qtbot.addWidget(row)
    row.select("a")
    row.show_only("c")
    assert not any(b.isChecked() for b in row.buttons.values())
    row.show_only("b")
    assert row.buttons["b"].isChecked()


def test_it_says_when_the_rest_is_waiting_for_the_old_window(ctx, control):
    """等着切回去时提示盖住正在说的字，不用等了字再回来。"""
    control.set_paste(True)
    line = control.window.line
    ctx.bridge.engine_event.emit("dictation_away", {"away": True})
    ctx.bridge.engine_event.emit("caption", {"stable": "今天天气", "tentative": ""})
    assert "切回刚才的窗口" in line.caption[0]
    ctx.bridge.engine_event.emit("dictation_away", {"away": False})
    assert line.caption == ("今天天气", "")
