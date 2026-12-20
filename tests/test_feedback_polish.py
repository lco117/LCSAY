"""跳转定位、预览时间戳、右下角发送统计、热键提示、VR 说明气泡、字幕调样式面板。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor

from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.hotkeys import HotkeyController
from lcsay.ui.main_window import MainWindow
from lcsay.ui.pin_window import PinWindow
from lcsay.ui.subtitle import SubtitleController, preview_entries


@pytest.fixture
def ctx(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    return AppContext(Settings())


@pytest.fixture
def window(ctx, qtbot):
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.resize(1000, 640)
    win.show()
    yield win
    win.allow_close()


@pytest.mark.parametrize("key", ["speaker/subtitle", "speaker/voice_id", "speaker/roster",
                                 "output/overlay", "asr/model"])
def test_jump_centers_the_target_row(window, qtbot, key):
    window.show_page_key(key)
    page = window.current_page
    area = page.scroll_area
    target = page.anchors[key.split("/")[1]]

    def centered() -> None:
        y = target.mapTo(area.viewport(), target.rect().center()).y()
        # 靠页首的行上面没得滚，其余都停在正中
        assert (area.verticalScrollBar().value() == 0
                or abs(y - area.viewport().height() / 2) <= 3), y
        assert 0 <= y <= area.viewport().height()

    qtbot.waitUntil(centered, timeout=2000)


def test_bottom_padding_goes_away_after_leaving(window, qtbot):
    window.show_page_key("speaker/subtitle")
    page = window.current_page
    qtbot.wait(50)
    window.show_page_key("log")
    assert page.body.contentsMargins().bottom() == 22


def test_preview_timestamps_stay_put(ctx):
    first = preview_entries(3, True, True, 1000.0)
    assert first == preview_entries(3, True, True, 1000.0)
    assert len({entry.time for entry in first}) == 3
    assert all(not entry.speaker for entry in preview_entries(3, True, True, 1000.0, False))


def test_tts_stop_hotkey_explains_itself_when_interpreting_is_off(ctx):
    keys = HotkeyController(ctx)
    ctx.settings.tts_enabled = False
    keys.sync_optional("tts_stop_hotkey")
    text, ok = keys.notes["tts_stop_hotkey"]
    assert text and ok is None


def test_help_bubble_shows_up_in_the_vr_picture(window, qtbot):
    from lcsay.ui.vr.mirror import RENDER_SCALE, WindowMirror
    from lcsay.ui.widgets.bubble import BACK, tips

    mirror = WindowMirror(window)
    anchor = window.status_bar
    spot = QPoint(200, window.height() - 80)
    before = mirror.frame()
    tips().show_for(anchor, "VR 里也要看得到")
    try:
        bubble = tips().bubble
        bubble.move(window.mapToGlobal(spot))
        after = mirror.frame()
        at = (spot + QPoint(4, bubble.height() // 2)) * RENDER_SCALE
        assert after.pixelColor(at) == QColor(BACK) != before.pixelColor(at)
    finally:
        tips().hide()


def test_style_panel_follows_the_preview(ctx, qtbot):
    ctx.settings.speaker_view = "subtitle"
    controller = SubtitleController(ctx)
    ctx.set_speaker_preview(True)
    panel = controller.panel
    assert panel is not None and panel.isVisible()
    panel.form.widgets["subtitle_lines"].setValue(2)
    assert len(controller.window.entries) == 2
    panel.form.widgets["speaker_show_name"].setChecked(False)
    panel.form.widgets["speaker_show_lang"].setChecked(False)     # 语言小标也算说话人前的标签
    assert all(not entry.speaker for entry in controller.window.entries)
    ctx.set_speaker_preview(False)
    assert controller.panel is None
    controller.close()


def test_style_panel_lives_inside_the_window_while_in_vr(window, ctx):
    ctx.settings.speaker_view = "subtitle"
    window.setProperty("mirrored", True)
    controller = SubtitleController(ctx)
    controller.main_window = window
    ctx.set_speaker_preview(True)
    assert controller.panel.parentWidget() is window and not controller.panel.isWindow()
    ctx.set_speaker_preview(False)
    controller.close()


def test_dragging_the_chat_window_never_enters_the_system_move_loop(ctx, qtbot):
    pin = PinWindow(ctx.tokens, x=100, y=100)
    qtbot.addWidget(pin)
    pin.show()
    start = pin.pos()
    qtbot.mousePress(pin, Qt.MouseButton.LeftButton, pos=QPoint(60, 12))
    pin._drag_to(pin.mapToGlobal(QPoint(60, 12)) + QPoint(30, 20))
    qtbot.mouseRelease(pin, Qt.MouseButton.LeftButton, pos=QPoint(60, 12))
    assert pin.pos() == start + QPoint(30, 20)
    assert pin._drag is None
    pin.destroy_window()
