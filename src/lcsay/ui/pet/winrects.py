"""桌面上看得见的窗口在哪儿：给桌宠当能站、能撞的实体。只问位置，不读标题和内容。"""

from __future__ import annotations

import logging
import os

from ...pet_brain import Obstacle

log = logging.getLogger("ui.pet")

#: 桌面、任务栏这些不算窗口
SKIP_CLASSES = frozenset({"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"})
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x20
WS_EX_TOOLWINDOW = 0x80
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
MIN_SIZE = (120, 60)


def to_logical(box: tuple[int, int, int, int], left: int, top: int,
               scale: float) -> tuple[float, float, float, float]:
    """物理像素换成 Qt 的逻辑坐标：屏幕左上角两边一致，尺寸按缩放比除。"""
    return (left + (box[0] - left) / scale, top + (box[1] - top) / scale,
            left + (box[2] - left) / scale, top + (box[3] - top) / scale)


def _raw(skip: set[int]) -> list[tuple[int, tuple[int, int, int, int]]]:
    """(句柄, 物理像素矩形)，按层叠顺序从上到下。"""
    import ctypes
    from ctypes import wintypes

    user32, dwmapi = ctypes.windll.user32, ctypes.windll.dwmapi
    found: list[tuple[int, tuple[int, int, int, int]]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _lparam):
        handle = int(hwnd or 0)
        if handle in skip or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & (WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW):
            return True
        cloaked = ctypes.c_int(0)
        dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked),
                                     ctypes.sizeof(cloaked))
        if cloaked.value:                       # 别的虚拟桌面上、挂起的商店应用
            return True
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        if name.value in SKIP_CLASSES:
            return True
        rect = wintypes.RECT()
        if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect),
                                        ctypes.sizeof(rect)) != 0:
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
        if rect.right - rect.left >= MIN_SIZE[0] and rect.bottom - rect.top >= MIN_SIZE[1]:
            found.append((handle, (rect.left, rect.top, rect.right, rect.bottom)))
        return True

    user32.EnumWindows(each, 0)
    return found


def obstacles(left: int, top: int, width: int, height: int, scale: float,
              skip: set[int]) -> list[Obstacle]:
    """这块屏幕上的窗口。`left/top/width/height` 是屏幕的逻辑矩形。"""
    if os.name != "nt":
        return []
    try:
        raw = _raw(skip)
    except Exception as exc:                    # noqa: BLE001
        log.debug("读窗口位置失败：%s", exc)
        return []
    out = []
    for handle, box in raw:
        x0, y0, x1, y1 = to_logical(box, left, top, scale or 1.0)
        if x1 > left and x0 < left + width and y1 > top and y0 < top + height:
            out.append(Obstacle(handle, x0, y0, x1, y1))
    return out
