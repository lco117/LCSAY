"""字幕小窗：聊天式追加、按原句配对译文、缩放几何、一次性窗口，以及 Tk 冒烟测试。"""
from __future__ import annotations

import re
import time

import pytest

from lcsay.pinbox import (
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


# ---------- Tk 冒烟 ----------
def _root():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"没有可用的 Tk 显示环境：{exc}")
    root.withdraw()
    return root


def _rows(box) -> list[str]:
    raw = box.text.get("1.0", "end").strip().splitlines()
    return [re.sub(r"^\d\d:\d\d:\d\d\t", "", line) for line in raw]


def test_pinbox_appends_downwards_and_keeps_all_history():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root, title="扬声器通道")
    try:
        for index in range(25):
            box.append(f"第{index}句")
        root.update()
        rows = _rows(box)
        # 聊天室式：最旧的在最上面，最新的贴着底部，历史一条都不丢
        assert len(rows) == 25
        assert rows[0] == "第0句"
        assert rows[-1] == "第24句"
        assert box.lines[0] == "第0句"
        # 每一行前面都带 HH:MM:SS（窗口很长，没有时间戳分不清哪句是刚才的）
        raw = box.text.get("1.0", "end").strip().splitlines()
        assert all(re.match(r"^\d\d:\d\d:\d\d\t", line) for line in raw)
        assert box.title == "扬声器通道"
    finally:
        box.destroy()
        root.destroy()


def test_pinbox_history_limit_trims_oldest():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root, style=PinStyle(history_limit=3))
    try:
        for index in range(6):
            box.append(f"第{index}句")
        root.update()
        assert box.lines == ["第3句", "第4句", "第5句"]
        assert _rows(box) == ["第3句", "第4句", "第5句"]
    finally:
        box.destroy()
        root.destroy()


def test_pinbox_close_clears_history():
    root = _root()
    from lcsay.pinbox import PinBox

    closed: list[bool] = []
    box = PinBox(root, on_close=lambda: closed.append(True))
    try:
        box.append("第一句")
        box.append("第二句")
        root.update()
        box.close()                       # 点 ×
        root.update()
        assert box.lines == []
        assert closed == [True]
    finally:
        root.destroy()


def test_stamp_round_trip_and_bad_input():
    assert stamp(1700000000) == time.strftime("%H:%M:%S", time.localtime(1700000000))
    assert stamp(None) == ""


def test_default_size_is_about_ten_lines():
    width, height = default_size()
    assert width == DEFAULT_WIDTH               # 宽度保持现在的 520
    assert height >= 10 * DEFAULT_LINE_HEIGHT   # 高度至少十行字


def test_apply_geometry_clamps_to_minimum():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root)
    try:
        box.apply_geometry(10, 10)              # 拖到看不见的尺寸也要能被拉回来
        assert (box.width, box.height) == (MIN_WIDTH, MIN_HEIGHT)
    finally:
        box.destroy()
        root.destroy()


def test_resize_reports_new_size():
    root = _root()
    from lcsay.pinbox import PinBox

    seen: list[tuple[int, int]] = []
    box = PinBox(root, on_style_change=lambda style: seen.append(
        (style.width, style.height)))
    try:
        box.apply_geometry(640, 320)
        box._notify_resize()                    # 松手时才落盘
        assert seen == [(640, 320)]
        assert box.style.width == 640 and box.style.height == 320
    finally:
        box.destroy()
        root.destroy()


def test_apply_style_changes_font_and_flags():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root)
    try:
        box.append("一句")
        root.update()
        box.apply_style(PinStyle(font_size=18, line_height=30, show_time=False,
                                 opacity=0.7))
        root.update()
        assert "18" in str(box.text.cget("font"))
        rows = box.text.get("1.0", "end").strip().splitlines()
        assert rows == ["一句"]                 # 关掉时间戳：行首不再有 HH:MM:SS
    finally:
        box.destroy()
        root.destroy()


def test_gear_menu_opens_and_closes():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root)
    try:
        box.open_style_menu()
        root.update()
        assert box._style_win is not None
        box.open_style_menu()                   # 再点一次 = 收起来
        assert box._style_win is None
    finally:
        box.destroy()
        root.destroy()


# ---------- 一行 ASR + 一行译文 ----------
def test_translation_goes_under_its_own_asr_row():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root)
    try:
        box.begin_caption()
        box.update_caption("first")
        box.finish_caption("first.")
        box.update_caption("second")            # 下一句的 ASR 已经长出来了
        box.set_translation("translated first")  # 第一句的译文这时才回来
        root.update()
        rows = box.rows
        assert [r.src for r in rows] == ["first.", "second"]
        assert rows[0].dst == "translated first"
        assert rows[1].dst == ""                # 第二句还在等它自己的译文
        box.finish_caption("second.")
        box.set_translation("translated second")
        root.update()
        text = [line.split("\t", 1)[-1].strip() for line in
                box.text.get("1.0", "end").strip().splitlines()]
        # 一条时间戳两行：ASR 在上面，译文缩进在下面；顺序不能乱
        assert text[:4] == ["first.", "translated first",
                           "second.", "translated second"]
        assert len(box.text.get("1.0", "end").strip().splitlines()) == 4
    finally:
        box.destroy()
        root.destroy()


def test_caption_row_is_replaced_not_appended():
    """实时转录不能每 400 ms 长出一行：同一句只占一行。"""
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root)
    try:
        for n in range(1, 6):
            box.update_caption("一" * n)
            root.update()
        rows = box.rows
        assert len(rows) == 1
        assert rows[0].src == "一" * 5
        assert rows[0].kind == "live"
        box.update_caption("", "猜的")
        root.update()
        assert box.rows[0].kind == "live-dim"
    finally:
        box.destroy()
        root.destroy()


def test_append_splits_embedded_newlines():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root)
    try:
        box.append("第一行" + chr(10) + "第二行")
        root.update()
        assert box.lines == ["第一行", "第二行"]
        rows = box.text.get("1.0", "end").strip().splitlines()
        assert len(rows) == 2
    finally:
        box.destroy()
        root.destroy()


def test_drop_caption_removes_the_line():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root)
    try:
        box.append("已有的一行")
        box.update_caption("还没说完")
        root.update()
        assert len(box.rows) == 2
        box.drop_caption()
        root.update()
        assert [r.src for r in box.rows] == ["已有的一行"]
        assert box.text.get("1.0", "end").strip().splitlines()[0].endswith("已有的一行")
    finally:
        box.destroy()
        root.destroy()


# ---------- 边框命中：只有边框才给 resize 光标 ----------
def test_edge_hit_is_border_only():
    from types import SimpleNamespace

    from lcsay.pinbox import EDGE, PinBox

    stub = SimpleNamespace(width=520, height=260)
    edge_for = PinBox._edge_for.__get__(stub)
    assert edge_for(1, 1) == "nw"
    assert edge_for(EDGE - 1, 130) == "w"
    assert edge_for(519, 130) == "e"
    assert edge_for(260, 1) == "n"
    assert edge_for(260, 259) == "s"
    # 中间这一大块永远是箭头（以前整窗都是 resize 光标）
    assert edge_for(260, 130) is None
    assert edge_for(EDGE + 1, EDGE + 1) is None
    assert edge_for(520 - EDGE - 1, 260 - EDGE - 1) is None
    assert edge_for(-3, 5) is None
    assert edge_for(900, 900) is None


def test_window_configure_keeps_layout_in_sync():
    """窗口真实尺寸变了就跟着重排（否则右上角按钮会跑到窗口外面）。"""
    root = _root()
    from types import SimpleNamespace

    from lcsay.pinbox import PinBox

    box = PinBox(root)
    try:
        box._on_configure(SimpleNamespace(widget=box.win, width=700, height=400))
        assert (box.width, box.height) == (700, 400)
        assert box.style.width == 700
        # 齿轮按钮的位置应当落在窗口内（按钮平时隐藏，鼠标进来才出现）
        assert box._btn_slots["gear"][0] <= 700 - 18
        assert box._btn_slots["close"][0] + 22 <= 700
    finally:
        box.destroy()
        root.destroy()


def test_untranslated_does_not_duplicate_the_source_line():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root)
    try:
        box.update_caption("一句没翻出来的话")
        box.finish_caption("一句没翻出来的话")
        box.set_translation("一句没翻出来的话", {"untranslated": True})
        root.update()
        rows = box.rows
        assert len(rows) == 1 and rows[0].dst == ""      # 只留上面那行原文
        # 这一句的配对机会已经用掉：下一句译文不会被接到它身上
        box.update_caption("下一句")
        box.finish_caption("下一句")
        box.set_translation("next translated")
        root.update()
        assert [r.dst for r in box.rows] == ["", "next translated"]
    finally:
        box.destroy()
        root.destroy()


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


# ---------- 译文按原句配对 ----------
def test_translation_pairs_by_source_even_out_of_order():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root)
    try:
        for sentence in ("A one.", "B two.", "C three."):
            box.update_caption(sentence)
            box.finish_caption(sentence)
        # 第二句的译文先回来；一条长译文里带换行也只属于它自己那一句
        box.set_translation("乙" + chr(10) + "二", {"src": "B two."})
        box.set_translation("甲", {"src": "A one."})
        box.set_translation("丙", {"src": "C three."})
        root.update()
        assert [(r.src, r.dst) for r in box.rows] == [
            ("A one.", "甲"), ("B two.", "乙 二"), ("C three.", "丙")]
    finally:
        box.destroy()
        root.destroy()


def test_stateless_window_has_no_timestamps_anywhere():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root, title="图像识别", stateless=True,
                 style=PinStyle(show_time=True))
    try:
        assert box.style.show_time is False
        box.append("Start" + chr(10) + "Options", pairable=True)
        box.set_translation("开始", {"src": "Start"})
        box.set_translation("选项", {"src": "Options"})
        root.update()
        shown = box.text.get("1.0", "end").strip().splitlines()
        assert shown == ["Start", "开始", "Options", "选项"]
        assert not any(re.match(r"^\d\d:\d\d", line) for line in shown)
        assert box.copy_text().splitlines() == ["Start", "开始", "Options", "选项"]
        assert "(" not in box.copy_text()
    finally:
        box.destroy()
        root.destroy()


def test_live_caption_shows_a_caret_until_final():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root, style=PinStyle(show_time=False))
    try:
        box.update_caption("still talking")
        root.update()
        assert box.text.get("1.0", "end").strip().endswith("▍")
        box.finish_caption("still talking.")
        root.update()
        assert box.text.get("1.0", "end").strip() == "still talking."
        assert "▍" not in box.copy_text()
    finally:
        box.destroy()
        root.destroy()


def test_empty_placeholder_toggles_with_content():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root)
    try:
        root.update()
        assert box.empty_label.winfo_manager() == "place"
        box.append("有内容了")
        root.update()
        assert box.empty_label.winfo_manager() == ""
    finally:
        box.destroy()
        root.destroy()


def test_style_menu_follows_window_drag():
    root = _root()
    from lcsay.pinbox import PinBox

    box = PinBox(root, x=100, y=100)
    try:
        root.update()
        box.open_style_menu()
        root.update()
        before = box._style_win.winfo_x()
        box._place_style_menu(300, 100)       # 窗口被拖到右边 200 px
        root.update()
        assert box._style_win.winfo_x() - before == 200
    finally:
        box.destroy()
        root.destroy()
