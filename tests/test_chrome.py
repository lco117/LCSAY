"""自绘窗口栏：拖动、缩放、最大化往返、状态同步。

需要真实桌面会话（CI 的 windows runner 没有），否则跳过。
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from lcsay.chrome import WindowChrome, work_area
from lcsay.theme import DARK, LIGHT


@pytest.fixture(scope="module")
def chrome(tk_root):
    tk_root.minsize(1000, 760)
    tk_root.geometry("1000x760+160+120")
    tk_root.update()
    bar = WindowChrome(tk_root, DARK, "测试窗口")
    tk_root.update()
    yield bar
    bar.destroy()


def _event(x: int, y: int) -> SimpleNamespace:
    return SimpleNamespace(x_root=x, y_root=y, widget=None)


def test_work_area_is_sane(tk_root):
    x, y, w, h = work_area(tk_root)
    assert w > 0 and h > 0
    assert isinstance(x, int) and isinstance(y, int)


def test_borderless_and_palette(chrome, tk_root):
    if not chrome.host.available:
        pytest.skip("没有 Win32 窗口过程能力")
    x, y, w, h = chrome.host.rect()
    assert w > 1 and h > 1                     # 已经挂上且窗口有真实尺寸
    chrome.apply_palette(LIGHT)
    assert chrome.bar.cget("bg") == LIGHT.bg
    chrome.apply_palette(DARK)
    assert chrome.bar.cget("bg") == DARK.bg


def test_drag_moves_window(chrome, tk_root):
    if not chrome.host.available:
        pytest.skip("没有 Win32 窗口过程能力")
    tk_root.update()
    x, y, _w, _h = chrome.host.rect()
    chrome._drag_start(_event(x + 300, y + 12))
    chrome._drag_move(_event(x + 340, y + 52))
    tk_root.update()
    nx, ny, _w2, _h2 = chrome.host.rect()
    assert (nx, ny) == (x + 40, y + 40)
    chrome._drag = None


def test_resize_grip_changes_size(chrome, tk_root):
    if not chrome.host.available:
        pytest.skip("没有 Win32 窗口过程能力")
    tk_root.update()
    wa = work_area(tk_root)
    x, y, w, h = chrome.host.rect()
    # 拉大多少得看工作区还剩多少：小桌面上窗口可能已经贴着上限（CI runner），
    # 那再拖也不会变大 —— 这不是回归，是窗口管理器按上限截住了。
    dx = min(77, max(0, wa[2] - w))
    dy = min(55, max(0, wa[3] - h))
    if dx < 8 or dy < 8:
        pytest.skip(f"工作区只剩 {dx}x{dy} 可长，缩放先撞上限")
    chrome._resize_start(_event(x + w - 3, y + h - 3), "se")
    chrome._resize_move(_event(x + w + dx, y + h + dy))
    tk_root.update()
    nx, ny, nw, nh = chrome.host.rect()
    assert nx == x and ny == y
    assert nw > w and nh > h
    chrome._resize = None


def test_resize_respects_min_size(chrome, tk_root):
    if not chrome.host.available:
        pytest.skip("没有 Win32 窗口过程能力")
    tk_root.update()
    x, y, w, h = chrome.host.rect()
    chrome._resize_start(_event(x + w - 3, y + h - 3), "se")
    chrome._resize_move(_event(x - 2000, y - 2000))
    tk_root.update()
    nw, nh = chrome.host.rect()[2:]
    assert (nw, nh) == chrome._resize_limits()
    chrome._resize = None


def test_maximize_roundtrip_and_button_glyph(chrome, tk_root):
    if not chrome.host.available:
        pytest.skip("没有 Win32 窗口过程能力")
    tk_root.update()
    before = chrome.host.rect()
    wa = work_area(tk_root)
    chrome.toggle_maximize()
    for _ in range(6):
        tk_root.update()
    assert chrome.host.is_zoomed() is True
    assert chrome.btn_max.cget("text") == "❐"
    chrome.toggle_maximize()
    for _ in range(6):
        tk_root.update()
    assert chrome.host.is_zoomed() is False
    assert chrome.btn_max.cget("text") == "□"
    # 还原回来的尺寸由系统按工作区夹取：小桌面上原窗口可能比工作区还高，
    # 还原时会被压下来十几像素 —— 断言「回到 min(原尺寸, 工作区)」即可。
    ax, ay, aw, ah = chrome.host.rect()
    assert (ax, ay) == (before[0], before[1])
    assert abs(aw - min(before[2], wa[2])) <= 16
    assert abs(ah - min(before[3], wa[3])) <= 16


def test_zoomed_window_ignores_grips(chrome, tk_root):
    if not chrome.host.available:
        pytest.skip("没有 Win32 窗口过程能力")
    chrome.toggle_maximize()
    for _ in range(6):
        tk_root.update()
    try:
        x, y, w, h = chrome.host.rect()
        chrome._resize_start(_event(x + 5, y + 5), "se")
        assert chrome._resize is None          # 最大化时热区不接管
    finally:
        chrome.toggle_maximize()
        for _ in range(6):
            tk_root.update()


def test_close_uses_callback(tk_root):
    called = []
    tk = pytest.importorskip("tkinter")
    bar = WindowChrome(tk_root, DARK, "关闭测试", on_close=lambda: called.append(1))
    tk_root.update()
    bar.close()
    assert called == [1]
    bar.destroy()
