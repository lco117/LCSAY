"""左上角固定窗口：无限历史、聊天式追加、× 清空，以及一个 Tk 冒烟测试。"""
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
    push_line,
    push_time,
    stamp,
    trim_lines,
)


def test_push_line_keeps_only_recent():
    lines: list[str] = []
    for index in range(5):
        lines = push_line(lines, f"第{index}句", 3)
    assert lines == ["第2句", "第3句", "第4句"]


def test_push_line_ignores_blank():
    assert push_line(["有内容"], "   ", 3) == ["有内容"]
    assert push_line(["有内容"], "", 3) == ["有内容"]


def test_cap_text_truncates_with_ellipsis():
    out = cap_text("字" * 300)
    assert len(out) == 220
    assert out.endswith("…")
    assert cap_text("短句") == "短句"


def test_trim_lines_edge_cases():
    assert trim_lines(["a", "b"], 0) == []
    assert trim_lines([], 3) == []
    assert trim_lines(["a", "b", "c"], 10) == ["a", "b", "c"]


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
    return [re.sub(r"^\d\d:\d\d:\d\d  ", "", line) for line in raw]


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
        assert all(re.match(r"^\d\d:\d\d:\d\d  ", line) for line in raw)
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


def test_push_time_keeps_alignment():
    times: list[float] = []
    for index in range(4):
        times = push_time(times, 100.0 + index, 2)
    assert times == [102.0, 103.0]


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
