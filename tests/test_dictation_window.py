"""语音输入小窗：不抢焦点、开关带着边说边粘贴、和设置页互相跟着变、底部悬浮条让位。"""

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
from lcsay.ui.overlay_bar import OverlayDriver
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
    yield out
    out.close()


def test_opening_turns_pasting_on_and_closing_turns_it_off(ctx, control):
    control.set_open(True)
    assert control.window is not None and control.window.isVisible()
    assert ctx.settings.dictation_window and ctx.settings.dictation_paste
    control.window.cross.click()
    assert control.window is None
    assert not ctx.settings.dictation_window and not ctx.settings.dictation_paste


def test_restoring_it_at_startup_changes_nothing_else(ctx, control):
    ctx.settings.dictation_window = True
    control.sync()
    assert control.window is not None and not ctx.settings.dictation_paste


@pytest.mark.parametrize("unattended", [True, False])
def test_closing_stops_only_a_recording_nobody_else_stops(ctx, control, unattended):
    posted: list[str] = []
    ctx.bridge.engine_event.connect(lambda name, _data: posted.append(name))
    ctx.engine = SimpleNamespace(unattended=unattended)
    control.set_open(True)
    control.set_open(False)
    assert posted == (["toggle"] if unattended else [])


def test_window_never_takes_the_focus(ctx, control):
    control.set_open(True)
    flag = Qt.WindowType.WindowDoesNotAcceptFocus
    assert control.window.windowFlags() & flag == flag


def test_panel_and_settings_stay_in_step(ctx, control):
    control.set_open(True)
    window = control.window
    window.gear.click()
    assert not window.panel.isHidden()
    assert all(w.isHidden() for w in window.stop_widgets) and window.stop_widgets
    window.form.widgets["dictation_autostop"].setChecked(True)
    assert ctx.settings.dictation_autostop
    assert not any(w.isHidden() for w in window.stop_widgets)
    window.stop_row.buttons["60"].click()
    assert ctx.settings.dictation_autostop_s == 60
    ctx.settings.dictation_autostop_s = 45          # 设置页里填的，没有对应的按钮
    ctx.settings_changed.emit("dictation_autostop_s")
    assert not any(b.isChecked() for b in window.stop_row.buttons.values())
    ctx.settings.dictation_paste = False
    ctx.settings_changed.emit("dictation_paste")
    assert not window.form.widgets["dictation_paste"].isChecked()
    assert not window.form.widgets["dictation_autostop"].isEnabled()


def test_panel_opens_upwards_near_the_bottom_without_moving_the_bar(ctx, control):
    control.set_open(True)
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


def test_position_is_remembered(ctx, control):
    control.set_open(True)
    area = QGuiApplication.primaryScreen().availableGeometry()
    spot = QPoint(area.left() + 30, area.top() + 40)
    control.window.moved.emit(spot)
    control.set_open(False)
    control.set_open(True)
    assert control.window.origin == spot
    ctx.settings.dictation_x, ctx.settings.dictation_y = 19000, 19000     # 那块屏幕拔了
    control.set_open(False)
    control.set_open(True)
    assert area.contains(control.window.origin)


def test_shows_speech_then_goes_back_to_the_hint(ctx, control):
    control.set_open(True)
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


def test_bottom_overlay_steps_aside(ctx, control):
    driver = OverlayDriver(ctx, on_open_settings=lambda: None)
    try:
        driver.on_state({"phase": "recording", "level": 0.1})
        assert driver.bar.visible
        control.set_open(True)
        driver.on_state({"phase": "recording", "level": 0.1})
        assert not driver.bar.visible
        ctx.bridge.post("caption", {"stable": "你好", "tentative": ""})
        assert not driver.bar.visible
        control.set_open(False)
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
