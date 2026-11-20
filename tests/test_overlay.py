from __future__ import annotations

import pytest

from lcsay.overlay import SIZES, OverlayBar
from lcsay.theme import DARK, LIGHT


_ROOT = None


@pytest.fixture(scope="module")
def tk_root():
    """一个模块共用一个 Tk 根：反复 Tk()/destroy() 在 Windows 上偶尔会失败。"""
    global _ROOT
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("没有可用的 Tk 显示")
    root.withdraw()
    _ROOT = root
    yield root
    try:
        root.destroy()
    except Exception:
        pass
    _ROOT = None


def test_sizes_are_ordered():
    assert SIZES["small"]["w"] < SIZES["medium"]["w"] < SIZES["large"]["w"]
    assert SIZES["small"]["h"] < SIZES["medium"]["h"] < SIZES["large"]["h"]


def test_unknown_size_falls_back(tk_root):
    bar = OverlayBar(tk_root, DARK, size="huge")
    assert bar.size == "medium"
    bar.destroy()


def test_configure_style_switches_size_and_theme(tk_root):
    bar = OverlayBar(tk_root, DARK, size="medium")
    assert bar.width == SIZES["medium"]["w"]
    bar.configure_style(palette=LIGHT, size="small", opacity=0.6, gap=40)
    assert bar.size == "small"
    assert bar.width == SIZES["small"]["w"]
    assert bar.palette is LIGHT
    assert abs(bar.opacity - 0.6) < 1e-6
    assert bar.gap == 40
    bar.destroy()


def test_caption_trimming_keeps_reading_order(tk_root):
    bar = OverlayBar(tk_root, DARK, size="small")
    bar.show("监听中")
    bar.set_caption("今日はいい天気ですね", "本当にそう思いますよ、散歩でも")
    texts = [bar.canvas.itemcget(i, "text") for i in bar.canvas.find_all()
             if bar.canvas.type(i) == "text"]
    combined = "".join(texts)
    # 长文本会被裁，但稳定部分必须从左边保住（左边可以出现省略号）
    assert "今日" in combined or combined.startswith("…")
    assert len(combined) <= 80
    bar.destroy()


def test_level_threshold_updates(tk_root):
    bar = OverlayBar(tk_root, DARK)
    bar.show("监听中")
    bar.set_level(0.5)
    assert abs(bar._level - 0.5) < 1e-6
    bar.set_level(0.505)          # 小于 2% 的变化不重绘
    assert abs(bar._level - 0.5) < 1e-6
    bar.set_level(0.9)
    assert abs(bar._level - 0.9) < 1e-6
    bar.destroy()


def test_hide_clears_caption(tk_root):
    bar = OverlayBar(tk_root, DARK)
    bar.show("监听中")
    bar.set_caption("今日はいい天気", "ですね")
    bar.hide()
    assert bar.visible is False
    assert bar._caption == ("", "")
    bar.destroy()
