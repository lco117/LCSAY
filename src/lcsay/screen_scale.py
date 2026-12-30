"""第一次启动时界面用多大：看主屏在 Windows 缩放之后还剩多少地方。

Qt 已经跟着 Windows 的缩放走了，这里只管 Windows 没放大、屏幕又很大的情况（2K 屏配 100%、
4K 屏配 150%）：字在这种屏幕上偏小。1080p 和笔记本不放大，否则主窗口放不下。
在建 QApplication 之前就要用，所以直接问 Windows。
"""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes

log = logging.getLogger(__name__)

LARGE = 1.25
#: 除掉 Windows 缩放之后，主屏至少要这么宽、这么高才放大（主窗口最小 1000 × 700）
MIN_WIDTH, MIN_HEIGHT = 1600, 1300

_PER_MONITOR_V2 = -4
_PRIMARY = 1                            # MONITOR_DEFAULTTOPRIMARY


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


def pick(width: int, height: int, dpi: int) -> float:
    """屏幕的实际像素和 Windows 的 DPI（96 = 100%）→ 界面缩放。"""
    if min(width, height, dpi) <= 0:
        return 1.0
    ratio = dpi / 96
    return LARGE if width / ratio >= MIN_WIDTH and height / ratio >= MIN_HEIGHT else 1.0


def primary_screen() -> tuple[int, int, int]:
    """主屏的（宽, 高, DPI），都是实际像素。只在 Windows 上能用，问不到就抛 OSError。"""
    user32, shcore = ctypes.WinDLL("user32"), ctypes.WinDLL("shcore")
    switch = user32.SetThreadDpiAwarenessContext
    switch.argtypes, switch.restype = [wintypes.HANDLE], wintypes.HANDLE
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    user32.MonitorFromPoint.restype = wintypes.HANDLE
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MonitorInfo)]
    shcore.GetDpiForMonitor.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                        ctypes.POINTER(wintypes.UINT),
                                        ctypes.POINTER(wintypes.UINT)]
    before = switch(wintypes.HANDLE(_PER_MONITOR_V2))      # 不然拿到的是缩放过的假尺寸
    try:
        monitor = user32.MonitorFromPoint(wintypes.POINT(0, 0), _PRIMARY)
        info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
        x, y = wintypes.UINT(), wintypes.UINT()
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            raise OSError("GetMonitorInfoW")
        if shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(x), ctypes.byref(y)):
            raise OSError("GetDpiForMonitor")
    finally:
        if before:
            switch(before)
    box = info.rcMonitor
    return box.right - box.left, box.bottom - box.top, x.value


def suggested() -> float:
    """全新安装用的缩放；任何一步问不到都按 100%。"""
    if sys.platform != "win32":
        return 1.0
    try:
        return pick(*primary_screen())
    except (OSError, AttributeError) as exc:    # AttributeError：老 Windows 没有这个函数
        log.info("读不到屏幕缩放，界面按 100%% 显示：%s", exc)
        return 1.0
