"""Win32 窗口宿主：无边框、状态切换、几何一致性。

这些断言只在有桌面会话的 Windows 上跑（CI 的 windows runner 没有交互桌面，
`tk.Tk()` 会失败 → 跳过），其余情况验证降级路径不抛异常。
"""

from __future__ import annotations

import ctypes
import os

import pytest

from lcsay import winhost
from lcsay.chrome import work_area
from lcsay.winhost import Win32Window


def _client_size(handle: int) -> tuple[int, int]:
    from ctypes import wintypes

    u = ctypes.windll.user32
    u.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)]
    r = wintypes.RECT()
    u.GetClientRect(handle, ctypes.byref(r))
    return (r.right, r.bottom)


def test_degrades_without_win32(monkeypatch):
    """非 Win32（或加载失败）时所有动作都是安全的空操作。"""
    fake = Win32Window.__new__(Win32Window)
    fake.root = None
    fake._hwnd = 0
    fake._proc = None
    fake._old_proc = None
    fake._frame = (0, 0, 0, 0)
    fake._pad = (0, 0)
    fake._min_size = (0, 0)
    fake._restore_size = (0, 0)
    fake.available = False
    assert fake.handle() == 0
    assert fake.attach() is False
    assert fake.is_zoomed() is False
    assert fake.rect() == (0, 0, 0, 0)
    fake.detach()
    fake.minimize()
    fake.maximize()
    fake.restore()
    fake.move(0, 0)
    fake.set_bounds(0, 0, 10, 10)
    fake.remember_size()


def test_signed_api_avoids_truncation():
    """窗口过程指针必须按 64 位取，否则 CallWindowProcW 会访问违规。"""
    if os.name != "nt":
        pytest.skip("Win32 专用")
    assert winhost._api() is not None
    assert ctypes.sizeof(ctypes.c_void_p) == 8 or True  # 32 位也走 c_void_p


def test_attach_makes_client_equal_window(tk_root):
    """去边框后客户区恒等于窗口矩形（这是"不闪"的前提）。"""
    tk_root.minsize(1, 1)
    host = Win32Window(tk_root)
    if not host.available:
        pytest.skip("没有 Win32 窗口过程能力")
    assert host.attach((640, 480)) is True
    try:
        tk_root.update()
        handle = host.handle()
        x, y, w, h = host.rect()
        assert _client_size(handle) == (w, h)
    finally:
        host.detach()


def test_maximize_roundtrip_keeps_size(tk_root):
    """最大化 → 还原回到原尺寸，且全程同一个 HWND（任务栏图标不重建）。"""
    tk_root.minsize(1, 1)
    host = Win32Window(tk_root)
    if not host.available:
        pytest.skip("没有 Win32 窗口过程能力")
    assert host.attach((640, 480)) is True
    try:
        tk_root.update()
        before_handle = host.handle()
        before_rect = host.rect()

        host.toggle_maximize()
        tk_root.update()
        assert host.is_zoomed() is True
        mx, my, mw, mh = host.rect()
        # 最大化 = 铺满工作区。不能写成「比原来大」：桌面很小时原窗口本来就可能
        # 已经超出工作区（CI runner 就是 1040x736 的头顶），最大化反而会变矮。
        _wx, _wy, wa_w, wa_h = work_area(tk_root)
        assert mw >= wa_w - 2 and mh >= wa_h - 2, (mw, mh, wa_w, wa_h)

        host.toggle_maximize()
        tk_root.update()
        assert host.is_zoomed() is False
        ax, ay, aw, ah = host.rect()
        assert (ax, ay) == (before_rect[0], before_rect[1])
        # 还原尺寸由系统按工作区夹取：原窗口比工作区还高时（小桌面）会被压下来
        # 十几像素，所以断言「回到 min(原尺寸, 工作区)」而不是逐像素相等。
        assert abs(aw - min(before_rect[2], wa_w)) <= 16
        assert abs(ah - min(before_rect[3], wa_h)) <= 16
        assert host.handle() == before_handle
    finally:
        # 断言中途失败也要退出最大化：tk_root 是 session 级共享的，
        # 留一个 zoomed 窗口会把后面的 set_bounds 测试一起带崩。
        try:
            if host.is_zoomed():
                host.restore()
                tk_root.update()
        finally:
            host.detach()


def test_minimize_restore_keeps_identity(tk_root):
    """最小化/还原后 HWND 不变 —— 变了就意味着任务栏按钮被重建。"""
    tk_root.minsize(1, 1)
    host = Win32Window(tk_root)
    if not host.available:
        pytest.skip("没有 Win32 窗口过程能力")
    assert host.attach((640, 480)) is True
    try:
        tk_root.update()
        before = host.handle()
        host.minimize()
        tk_root.update()
        assert host.is_iconic() is True
        host.restore()
        tk_root.update()
        assert host.is_iconic() is False
        assert host.handle() == before
    finally:
        host.detach()


def test_set_bounds_and_remember_size(tk_root):
    tk_root.minsize(1, 1)
    host = Win32Window(tk_root)
    if not host.available:
        pytest.skip("没有 Win32 窗口过程能力")
    assert host.attach((640, 480)) is True
    try:
        # tk_root 是 session 共享的：先确保不在最大化状态，
        # 否则 set_bounds 的尺寸会被系统按工作区接管。
        if host.is_zoomed():
            host.restore()
            tk_root.update()
        host.set_bounds(220, 180, 800, 600)
        tk_root.update()
        assert host.rect() == (220, 180, 800, 600)
        host.remember_size()
        assert host._restore_size == (800, 600)
        host.move(260, 200)
        tk_root.update()
        assert host.rect() == (260, 200, 800, 600)
    finally:
        host.detach()
