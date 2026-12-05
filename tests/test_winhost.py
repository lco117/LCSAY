"""无边框窗口的 Win32 部分：缩放热区、WM_NCCALCSIZE、非 Windows 降级。

离屏平台上没有真 HWND，所以直接喂消息结构给 `nativeEvent`，指针位置用假的 QCursor。
"""

from __future__ import annotations

import ctypes
import os

import pytest
from PySide6.QtCore import QPoint

from lcsay.ui import window as winmod

windows_only = pytest.mark.skipif(os.name != "nt", reason="Win32 专用")


class _Cursor:
    point = QPoint()

    @classmethod
    def pos(cls) -> QPoint:
        return cls.point


@pytest.fixture
def frame(qtbot, monkeypatch):
    win = winmod.FramelessWindow()
    qtbot.addWidget(win)
    win.resize(800, 600)
    win.show()
    qtbot.waitExposed(win)
    monkeypatch.setattr(winmod, "QCursor", _Cursor)
    return win


def _hit(win, x: int, y: int) -> int:
    _Cursor.point = win.mapToGlobal(QPoint(x, y))
    return win._hit_test()


def test_edges_are_resize_zones(frame):
    assert _hit(frame, 1, 1) == winmod._HTTOPLEFT
    assert _hit(frame, 799, 1) == winmod._HTTOPRIGHT
    assert _hit(frame, 1, 599) == winmod._HTBOTTOMLEFT
    assert _hit(frame, 799, 599) == winmod._HTBOTTOMRIGHT
    assert _hit(frame, 1, 300) == winmod._HTLEFT
    assert _hit(frame, 799, 300) == winmod._HTRIGHT
    assert _hit(frame, 400, 1) == winmod._HTTOP
    assert _hit(frame, 400, 599) == winmod._HTBOTTOM
    assert _hit(frame, 400, 300) == winmod._HTCLIENT


def test_maximized_window_ignores_resize_zones(frame, qtbot):
    frame.showMaximized()
    qtbot.waitUntil(frame.isMaximized, timeout=2000)
    assert _hit(frame, 1, 1) == winmod._HTCLIENT


def test_degrades_without_win32(qtbot, monkeypatch):
    monkeypatch.setattr(winmod, "IS_WIN", False)
    win = winmod.FramelessWindow()
    qtbot.addWidget(win)
    assert win._native is False


@windows_only
def test_nccalcsize_eats_the_frame_and_pads_when_maximized(frame, monkeypatch):
    from ctypes import wintypes

    monkeypatch.setattr(winmod, "_maximized_pad", lambda _hwnd: (8, 9))
    frame._native = True
    params = winmod._NCCALCSIZE_PARAMS()
    params.rgrc[0] = wintypes.RECT(-8, -9, 1928, 1049)
    msg = wintypes.MSG()
    msg.message = winmod._WM_NCCALCSIZE
    msg.wParam = 1
    msg.lParam = ctypes.addressof(params)
    kind = b"windows_generic_MSG"
    assert frame.nativeEvent(kind, ctypes.addressof(msg)) == (True, 0)
    assert params.rgrc[0].left == -8             # 普通状态：客户区 = 整个窗口矩形
    # 双击标题栏最大化：系统已经是最大化，Qt 的状态还没跟上
    monkeypatch.setattr(winmod, "_is_zoomed", lambda _hwnd: True)
    assert not frame.isMaximized()
    frame.nativeEvent(kind, ctypes.addressof(msg))
    rc = params.rgrc[0]
    assert (rc.left, rc.top, rc.right, rc.bottom) == (0, 0, 1920, 1040)


@windows_only
def test_maximized_pad_is_positive():
    padx, pady = winmod._maximized_pad(0)
    assert padx > 0 and pady > 0
