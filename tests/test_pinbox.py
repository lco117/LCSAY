"""字幕小窗：纯模型（切行、样式、缩放几何）与 Qt 窗口（追加、按原句配对、齿轮面板）。"""

from __future__ import annotations

import time

import pytest
from PySide6.QtCore import QCoreApplication, QPoint, Qt

from lcsay.i18n import current_language, set_language
from lcsay.pin_model import (
    DEFAULT_LINE_HEIGHT,
    DEFAULT_WIDTH,
    MIN_HEIGHT,
    MIN_WIDTH,
    PinStyle,
    _height_for_lines,
    cap_text,
    default_size,
    resize_rect,
    split_lines,
    stamp,
)
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.pin_window import EDGE, PinWindow
from lcsay.ui.theme import tokens_for


# ---------- 纯模型 ----------
def test_split_lines_drops_blank_lines():
    assert split_lines("a" + chr(10) + "  " + chr(10) + " b ") == ["a", "b"]
    assert split_lines("") == []


def test_cap_text_truncates_with_ellipsis():
    out = cap_text("字" * 300)
    assert len(out) == 220
    assert out.endswith("…")
    assert cap_text("短句") == "短句"


# ---------- 窗口高度：默认「十行左右」 ----------
def test_default_height_is_about_ten_lines():
    height = _height_for_lines(10)
    assert height >= 10 * DEFAULT_LINE_HEIGHT
    assert height <= 10 * DEFAULT_LINE_HEIGHT + 60      # 标题栏 + 留白


def test_style_normalizes_bad_values():
    style = PinStyle(font_size=99, line_height=1, opacity=5, width=10,
                     height=-10, history_limit=-3, theme="紫").normalized()
    assert style.font_size == 32
    assert style.line_height >= style.font_size + 4
    assert style.opacity == 1.0
    assert style.width >= 280
    assert style.height == 0 or style.height >= 120
    assert style.history_limit == 0
    assert style.theme == "auto"


def test_style_round_trip():
    style = PinStyle(font_size=15, line_height=24, opacity=0.8, show_time=False,
                     history_limit=40, width=600, height=320, theme="light")
    again = PinStyle.from_dict(style.to_dict())
    assert again == style
    assert PinStyle.from_dict(None) == PinStyle()


def test_stamp_round_trip_and_bad_input():
    assert stamp(1700000000) == time.strftime("%H:%M:%S", time.localtime(1700000000))
    assert stamp(None) == ""


def test_default_size_is_about_ten_lines():
    width, height = default_size()
    assert width == DEFAULT_WIDTH               # 宽度保持现在的 520
    assert height >= 10 * DEFAULT_LINE_HEIGHT   # 高度至少十行字


# ---------- 缩放：被拖的那条边跟着鼠标走，对边不动 ----------
def test_resize_left_edge_keeps_right_edge_fixed():
    x, _y, w, _h = resize_rect("w", (100, 100, 500, 300), dx=-60, dy=0)
    assert (x, w) == (40, 560)                  # 往左拖 60：左边跟着走，变宽
    assert x + w == 600                         # 右边纹丝不动
    x, _y, w, _h = resize_rect("w", (100, 100, 500, 300), dx=80, dy=0)
    assert (x, w) == (180, 420) and x + w == 600


def test_resize_top_edge_keeps_bottom_edge_fixed():
    _x, y, _w, h = resize_rect("n", (100, 100, 500, 300), dx=0, dy=-50)
    assert (y, h) == (50, 350) and y + h == 400


def test_resize_clamps_without_moving_opposite_edge():
    x, y, w, h = resize_rect("nw", (100, 100, 500, 300), dx=1000, dy=1000)
    assert (w, h) == (MIN_WIDTH, MIN_HEIGHT)
    assert x + w == 600 and y + h == 400


def test_resize_right_and_bottom_do_not_move_origin():
    assert resize_rect("se", (10, 20, 500, 300), dx=40, dy=30) == (10, 20, 540, 330)


# ---------- Qt 窗口 ----------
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


def test_a_line_without_a_preview_shows_as_soon_as_it_ends(win):
    """很短的句子来不及预览就说完了：原文当场出现，不等译文回来。"""
    assert win.finish_caption("") is None and win.rows == []
    win.finish_caption("Yes.", 7)
    assert [(r.src, r.kind, r.line) for r in win.rows] == [("Yes.", "normal", 7)]
    win.set_translation("是的。", {"src": "Yes."})
    assert [(r.src, r.dst) for r in win.rows] == [("Yes.", "是的。")]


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


def test_resize_has_a_floor_and_is_reported(qtbot):
    seen: list[tuple[int, int]] = []
    window = PinWindow(tokens_for("dark"),
                       on_style_change=lambda s: seen.append((s.width, s.height)))
    qtbot.addWidget(window)
    window.show()
    window.resize(10, 10)                        # 拖到看不见的尺寸也要能被拉回来
    assert (window.width(), window.height()) == (MIN_WIDTH, MIN_HEIGHT)
    window.resize(640, 320)
    qtbot.waitUntil(lambda: bool(seen) and seen[-1] == (640, 320), timeout=2000)
    assert (window.pin_style.width, window.pin_style.height) == (640, 320)
    assert window.buttons["close"].geometry().right() <= 640      # 按钮跟着重排
    window.destroy_window()


def test_apply_style_changes_font_and_timestamps(win):
    win.append("一句")
    win.apply_style(PinStyle(font_size=18, line_height=30, show_time=False, opacity=0.7))
    assert win.pin_style.font_size == 18
    assert win.copy_text() == "一句"              # 关掉时间戳：行首不再有 HH:MM:SS


def test_gear_menu_toggles_and_follows_the_window(qtbot):
    window = PinWindow(tokens_for("dark"), x=100, y=100)
    qtbot.addWidget(window)
    window.show()
    window.open_style_menu()
    assert window._panel is not None
    before = window._panel.x()
    window.move(300, 100)
    qtbot.waitUntil(lambda: window._panel.x() - before == 200, timeout=2000)
    window.open_style_menu()                     # 再点一次 = 收起来
    qtbot.waitUntil(lambda: window._panel is None, timeout=2000)
    window.destroy_window()


def test_copy_swaps_in_a_check_only_when_something_was_copied(win, monkeypatch):
    monkeypatch.setattr("lcsay.ui.pin_window.set_clipboard", lambda _text: True)
    button = win.buttons["copy"]
    plain = button.icon().cacheKey()
    assert not win.copy_all()                    # 空窗口：什么都没复制，不装成功
    assert button.icon().cacheKey() == plain
    win.append("一句")
    assert win.copy_all()
    assert win._copied_timer.isActive()
    assert button.icon().cacheKey() != plain


def test_gear_stays_marked_while_its_panel_is_open(qtbot):
    window = PinWindow(tokens_for("dark"))
    qtbot.addWidget(window)
    window.show()
    gear = window.buttons["gear"]
    window.open_style_menu()
    assert gear.property("open") == "true"
    gear.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)    # 弹层抢走鼠标后的残留
    window._panel.close()
    qtbot.waitUntil(lambda: window._panel is None, timeout=2000)
    assert gear.property("open") == "false"
    window.destroy_window()


def test_edge_hit_is_border_only(win):
    """只有边框才给缩放光标，中间一大块永远是箭头。"""
    win.resize(520, 260)
    edge = win._edges_at
    assert edge(QPoint(1, 1)) == Qt.Edge.TopEdge | Qt.Edge.LeftEdge
    assert edge(QPoint(EDGE - 1, 130)) == Qt.Edge.LeftEdge
    assert edge(QPoint(519, 130)) == Qt.Edge.RightEdge
    assert edge(QPoint(260, 259)) == Qt.Edge.BottomEdge
    assert not edge(QPoint(260, 130))
    assert not edge(QPoint(EDGE + 1, EDGE + 1))


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh", speaker_view="window"))
    ensure_controllers(context)
    yield context
    set_language(previous)


def test_controller_close_turns_channel_off(qtbot, ctx):
    from lcsay.ui.pins import SpeakerPinController

    ctx.settings.speaker_pin = True
    ctx.settings.speaker_enabled = True
    controller = SpeakerPinController(ctx)
    controller.open()
    assert controller.window is not None
    ctx.bridge.engine_event.emit("speaker_caption", {"stable": "hel", "tentative": "lo"})
    ctx.bridge.engine_event.emit("speaker_caption", {"stable": "hello", "final": True})
    ctx.bridge.engine_event.emit("pin_append", {"text": "你好", "meta": {"src": "hello"}})
    assert controller.window.rows[0].dst == "你好"
    controller.window.close_window()
    assert controller.window is None
    assert ctx.settings.speaker_pin is False and ctx.settings.speaker_enabled is False
    ctx.settings.speaker_pin = True
    ctx.settings_changed.emit("speaker_pin")             # 重新勾上、没在监听：不弹
    assert controller.window is None
    ctx.speaker.listening_changed.emit(True)             # 开始监听：窗口回来
    assert controller.window is not None and controller.window.rows == []
    controller.close()


def test_window_waits_until_the_channel_listens(qtbot, ctx):
    from lcsay.ui.pins import SpeakerPinController

    assert ctx.settings.speaker_pin                      # 「显示窗口」开着也不在启动时弹
    controller = SpeakerPinController(ctx)
    ctx.saved.emit()                                     # 随便一次存盘
    assert controller.window is None
    ctx.speaker.listening_changed.emit(True)
    assert controller.window is not None
    controller.close()


def test_speaker_label_attaches_to_newest_unlabelled_row():
    from lcsay.ui.pin_window import PinFeed

    feed = PinFeed()
    feed.add_row("同一句话")
    feed.add_row("同一句话")
    assert feed.set_speaker("同一句话", "声音 1", "#fff")
    assert [row.speaker for row in feed.rows] == ["", "声音 1"]
    feed.set_speaker("同一句话", "声音 1", "#fff")
    assert [row.speaker for row in feed.rows] == ["声音 1", "声音 1"]
    assert feed.copy_text(False, False).splitlines()[0] == "声音 1: 同一句话"
    assert not feed.set_speaker("没有这句", "声音 2", "#000")


def test_speaker_label_finds_its_rows_by_history_line():
    from lcsay.ui.pin_window import PinFeed

    feed = PinFeed()
    feed.add_source("第一句。", 7)                      # 没开实时字幕：原文行由引擎给
    feed.add_source("第二句。", 7)
    feed.set_translation("one", {"src": "第一句。", "line": 7})
    assert feed.set_speaker("第一句。第二句。", "声音 1", "#fff", 7)
    assert [(r.speaker, r.dst) for r in feed.rows] == [("声音 1", "one"), ("声音 1", "")]


def test_long_history_is_not_measured_again_for_every_new_word(win, monkeypatch, qtbot):
    """以前每来几个新字就把所有历史行重新折行，四百句时说一句话界面要忙一百多毫秒。"""
    from lcsay.ui.pin_window import PinDelegate

    for i in range(120):
        win.feed.add_row(f"第 {i} 句", "a line of history")
    win.show()
    qtbot.waitUntil(lambda: all(row.measured for row in win.feed.rows))
    measured: list[str] = []
    real = PinDelegate._parts
    monkeypatch.setattr(PinDelegate, "_parts", lambda self, row, width, first: (
        measured.append(row.src), real(self, row, width, first))[1])
    asked: list[int] = []                    # 数 tall：sizeHint 由 Qt 调，换掉了它也不走新的
    tall = PinDelegate.tall
    monkeypatch.setattr(PinDelegate, "tall", lambda self, row, width, first: (
        asked.append(row.uid), tall(self, row, width, first))[1])
    win.update_caption("你好", "")
    QCoreApplication.processEvents()
    assert len(set(asked)) == 121                           # 多了一行，要重排
    measured.clear()
    asked.clear()
    win.update_caption("你好，", "今天")                     # 还是一行：只重画这一行
    QCoreApplication.processEvents()
    assert "你好，" in measured and len(set(asked)) <= 40    # 看得见的那几行，不是全部
    measured.clear()
    win.update_caption("今天说了很长很长的一句话，" * 12, "")   # 折成了好几行
    QCoreApplication.processEvents()
    last = win.list.visualRect(win.feed.index(120, 0))
    assert last.height() == win.feed.rows[-1].measured[1] > 3 * win.pin_style.line_height
    assert last.top() == win.list.visualRect(win.feed.index(119, 0)).bottom() + 1
    assert "第 5 句" not in measured                        # 早先的句子没有重新折行


def test_new_style_measures_every_line_again(win):
    win.feed.add_row("一句话", "a line")
    width = win.row_width()
    before = win._delegate().tall(win.feed.rows[0], width, True)
    win.pin_style.font_size, win.pin_style.line_height = 28, 60
    win._apply_view()
    assert win._delegate().tall(win.feed.rows[0], width, True) > before
