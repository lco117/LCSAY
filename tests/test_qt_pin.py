"""Qt 版扬声器 / 图像识别窗口：行为照搬 test_pinbox.py 的场景。"""

from __future__ import annotations

import pytest

from lcsay.i18n import current_language, set_language
from lcsay.pin_model import PinStyle
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.pin_window import PinWindow
from lcsay.ui.theme import tokens_for


@pytest.fixture
def win(qtbot):
    window = PinWindow(tokens_for("dark"), title="扬声器通道")
    qtbot.addWidget(window)
    yield window
    window.destroy_window()


def test_appends_downwards_and_keeps_history(win):
    for index in range(25):
        win.append(f"第{index}句")
    assert len(win.rows) == 25
    assert win.lines[0] == "第0句" and win.lines[-1] == "第24句"
    first = win.copy_text().splitlines()[0]
    assert first.endswith("第0句") and first[2] == ":"        # 带 HH:MM:SS


def test_history_limit_trims_oldest(qtbot):
    window = PinWindow(tokens_for("dark"), style=PinStyle(history_limit=3))
    qtbot.addWidget(window)
    for index in range(6):
        window.append(f"第{index}句")
    assert window.lines == ["第3句", "第4句", "第5句"]
    window.destroy_window()


def test_close_clears_history_and_notifies(qtbot):
    closed: list[bool] = []
    window = PinWindow(tokens_for("dark"), on_close=lambda: closed.append(True))
    qtbot.addWidget(window)
    window.append("第一句")
    window.close_window()
    assert window.lines == [] and closed == [True]


def test_translation_goes_under_its_own_asr_row(win):
    win.update_caption("first")
    win.finish_caption("first.")
    win.update_caption("second")             # 下一句的 ASR 已经长出来了
    win.set_translation("translated first")  # 第一句的译文这时才回来
    rows = win.rows
    assert [r.src for r in rows] == ["first.", "second"]
    assert rows[0].dst == "translated first" and rows[1].dst == ""


def test_caption_row_is_replaced_not_appended(win):
    for n in range(1, 6):
        win.update_caption("一" * n)
    assert len(win.rows) == 1 and win.rows[0].kind == "live"
    win.update_caption("", "猜的")
    assert win.rows[0].kind == "live-dim"


def test_drop_caption_and_split_lines(win):
    win.append("第一行\n第二行")
    win.update_caption("还没说完")
    win.drop_caption()
    assert win.lines == ["第一行", "第二行"]


def test_untranslated_does_not_take_the_next_translation(win):
    win.update_caption("一句没翻出来的话")
    win.finish_caption("一句没翻出来的话")
    win.set_translation("一句没翻出来的话", {"untranslated": True})
    assert len(win.rows) == 1 and win.rows[0].dst == ""
    win.update_caption("下一句")
    win.finish_caption("下一句")
    win.set_translation("next translated")
    assert [r.dst for r in win.rows] == ["", "next translated"]


def test_translation_pairs_by_source_even_out_of_order(win):
    for sentence in ("A one.", "B two.", "C three."):
        win.update_caption(sentence)
        win.finish_caption(sentence)
    win.set_translation("乙\n二", {"src": "B two."})
    win.set_translation("甲", {"src": "A one."})
    win.set_translation("丙", {"src": "C three."})
    assert [(r.src, r.dst) for r in win.rows] == [
        ("A one.", "甲"), ("B two.", "乙 二"), ("C three.", "丙")]


def test_stateless_window_has_no_timestamps(qtbot):
    window = PinWindow(tokens_for("light"), title="图像识别", stateless=True,
                       style=PinStyle(show_time=True))
    qtbot.addWidget(window)
    assert window.pin_style.show_time is False
    window.append("Start\nOptions", pairable=True)
    window.set_translation("开始", {"src": "Start"})
    window.set_translation("选项", {"src": "Options"})
    assert window.copy_text().splitlines() == ["Start", "开始", "Options", "选项"]
    window.grab()                                       # 画一遍不抛异常
    window.destroy_window()


def test_live_caret_never_copied_and_placeholder_toggles(win):
    win.show()
    assert win.empty.isVisible()
    win.update_caption("still talking")
    assert not win.empty.isVisible()
    assert "▍" not in win.copy_text()
    win.grab()


def test_gear_panel_edits_style_and_reports(qtbot):
    seen: list[PinStyle] = []
    window = PinWindow(tokens_for("dark"), on_style_change=seen.append)
    qtbot.addWidget(window)
    window.show()
    window.open_style_menu()
    panel = window._panel
    assert panel is not None
    panel.size_box.setValue(20)
    assert window.pin_style.font_size == 20
    qtbot.waitUntil(lambda: bool(seen), timeout=2000)   # 合并 250 ms 后落盘
    assert seen[-1].font_size == 20
    panel._reset()
    assert window.pin_style.font_size == PinStyle().font_size
    panel.close()
    window.destroy_window()


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh"))
    ensure_controllers(context)
    yield context
    set_language(previous)


def test_controller_close_turns_channel_off(qtbot, ctx):
    from lcsay.ui.pins import SpeakerPinController

    ctx.settings.speaker_pin = True
    ctx.settings.speaker_enabled = True
    controller = SpeakerPinController(ctx)
    controller.start()
    assert controller.window is not None
    ctx.bridge.engine_event.emit("speaker_caption", {"stable": "hel", "tentative": "lo"})
    ctx.bridge.engine_event.emit("speaker_caption", {"stable": "hello", "final": True})
    ctx.bridge.engine_event.emit("pin_append", {"text": "你好", "meta": {"src": "hello"}})
    assert controller.window.rows[0].dst == "你好"
    controller.window.close_window()
    assert controller.window is None
    assert ctx.settings.speaker_pin is False and ctx.settings.speaker_enabled is False
    ctx.settings.speaker_pin = True
    controller.sync()                                    # 设置页重新勾上：窗口回来
    assert controller.window is not None and controller.window.rows == []
    controller.close()
