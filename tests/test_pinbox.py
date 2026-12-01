"""左上角固定窗口：行数上限、截断，以及一个 Tk 冒烟测试。"""
from __future__ import annotations

import pytest

from lcsay.pinbox import cap_text, push_line, trim_lines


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

    box = PinBox(root, title="系统声音", lines=2)
    try:
        box.append("第一句")
        box.append("第二句")
        box.append("第三句")          # 超过两行，最旧的一条被挤掉
        root.update()
        text = box.text.get("1.0", "end").strip().splitlines()
        assert text == ["第三句", "第二句"]
        assert box.title == "系统声音"
    finally:
        box.destroy()
        root.destroy()
