"""抓屏：GDI BitBlt，不依赖 Pillow / mss / dxcam。

为什么自己写：这三者都得进打包（Pillow 已在 spec 里显式排除），而我们要的只是
「一块矩形区域的像素」。GDI 这条路是纯 ctypes，零依赖、零 DLL，开机即用。

两个必须处理对的细节：

1. **行序**：DIB 默认是 bottom-up，直接用会得到上下颠倒的画面。
   传负的 `biHeight` 要 top-down，一次 copy 拿到正序。
2. **多显示器**：`GetDC(0)` 拿的是主屏。截图坐标用虚拟屏幕原点
   （`SM_XVIRTUALSCREEN`）才能覆盖左侧/上方的副屏，否则副屏区域全是黑的。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

import numpy as np

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def virtual_screen() -> tuple[int, int, int, int]:
    """整个虚拟屏幕的 (左, 上, 宽, 高)。多显示器时左/上可能是负数。"""
    user32 = ctypes.windll.user32
    return (user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
            user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
            user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
            user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))


def clamp_region(region) -> tuple[int, int, int, int] | None:
    """把用户框选的 (left, top, right, bottom) 夹到虚拟屏幕内并保证宽高为正。"""
    left, top, width, height = virtual_screen()
    if width <= 0 or height <= 0:
        return None
    if region is None:
        return left, top, left + width, top + height
    try:
        x0, y0, x1, y1 = (int(v) for v in region)
    except (TypeError, ValueError):
        return None
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    x0 = max(left, min(x0, left + width - 1))
    y0 = max(top, min(y0, top + height - 1))
    x1 = max(x0 + 1, min(x1, left + width))
    y1 = max(y0 + 1, min(y1, top + height))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None
    return x0, y0, x1, y1


def grab(region=None) -> np.ndarray | None:
    """抓一块屏幕，返回 (高, 宽, 3) 的 BGR uint8。失败返回 None。

    返回的是**连续可写**数组：后续的裁剪、缩放、差分都能直接在上面做。
    """
    box = clamp_region(region)
    if box is None:
        return None
    left, top, right, bottom = box
    width, height = right - left, bottom - top
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    screen_dc = user32.GetDC(0)
    if not screen_dc:
        return None
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    result = None
    if mem_dc and bitmap:
        gdi32.SelectObject(mem_dc, bitmap)
        ok = gdi32.BitBlt(mem_dc, 0, 0, width, height, screen_dc, left, top, SRCCOPY)
        if ok:
            info = BITMAPINFO()
            info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            info.bmiHeader.biWidth = width
            info.bmiHeader.biHeight = -height          # 负数 = 自上而下
            info.bmiHeader.biPlanes = 1
            info.bmiHeader.biBitCount = 32
            info.bmiHeader.biCompression = 0           # BI_RGB
            buffer = np.empty((height, width, 4), dtype=np.uint8)
            lines = gdi32.GetDIBits(
                mem_dc, bitmap, 0, height,
                buffer.ctypes.data_as(ctypes.c_void_p),
                ctypes.byref(info), DIB_RGB_COLORS)
            if lines:
                result = np.ascontiguousarray(buffer[:, :, :3])
    if bitmap:
        gdi32.DeleteObject(bitmap)
    if mem_dc:
        gdi32.DeleteDC(mem_dc)
    user32.ReleaseDC(0, screen_dc)
    return result


def thumb_gray(frame: np.ndarray, scale: int = 4) -> np.ndarray:
    """缩略灰度图，用于帧间差分（差分只看结构，不看颜色）。"""
    if frame is None or frame.size == 0:
        return np.zeros((1, 1), dtype=np.uint8)
    step = max(1, int(scale))
    small = frame[::step, ::step, :3].astype(np.uint16)
    # 0.114B + 0.587G + 0.299R（BGR 顺序）
    gray = (small[:, :, 0] * 114 + small[:, :, 1] * 587 + small[:, :, 2] * 299) // 1000
    return gray.astype(np.uint8)


def diff_ratio(prev: np.ndarray | None, cur: np.ndarray, threshold: int = 12) -> float:
    """两帧缩略灰度图的差异比例（0~1）。尺寸不一致或没有上一帧时返回 1。"""
    if prev is None or prev.shape != cur.shape:
        return 1.0
    delta = np.abs(cur.astype(np.int16) - prev.astype(np.int16))
    return float((delta > threshold).mean())
