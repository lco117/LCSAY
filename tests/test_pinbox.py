"""左上角固定窗口：行数上限、截断，以及一个 Tk 冒烟测试。"""
from __future__ import annotations

import re
import time

import pytest

from lcsay.pinbox import cap_text, push_line, push_time, stamp, trim_lines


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


def test_pinbox_renders_newest_first():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except Exception:  # noqa: BLE001
        pytest.skip("没有可用的 Tk 显示环境")
    root.withdraw()
    from lcsay.pinbox import PinBox

    box = PinBox(root, title="扬声器通道", lines=2)
    try:
        box.append("第一句")
        box.append("第二句")
        box.append("第三句")          # 超过两行，最旧的一条被挤掉
        root.update()
        raw = box.text.get("1.0", "end").strip().splitlines()
        text = [re.sub(r"^\d\d:\d\d:\d\d  ", "", line) for line in raw]
        assert text == ["第三句", "第二句"]
        # 每一行前面都带 HH:MM:SS（窗口只留最近几行，没有时间戳分不清新旧）
        assert all(re.match(r"^\d\d:\d\d:\d\d  ", line) for line in raw)
        assert box.title == "扬声器通道"
    finally:
        box.destroy()
        root.destroy()


def test_stamp_round_trip_and_bad_input():
    assert stamp(1700000000) == time.strftime("%H:%M:%S", time.localtime(1700000000))
    assert stamp(None) == ""


def test_push_time_keeps_alignment():
    times: list[float] = []
    for index in range(4):
        times = push_time(times, 100.0 + index, 2)
    assert times == [102.0, 103.0]
