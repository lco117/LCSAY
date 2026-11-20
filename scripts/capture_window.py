"""截图小工具（文档用的界面截图）：纯 ctypes + GDI，不依赖 Pillow/PowerShell。

两种抓法：
  capture(hwnd, w, h, out)          窗口内容（PrintWindow，受遮挡影响小；
                                    但对分层窗口——比如悬浮条——会是黑的）
  grab_screen(x, y, w, h)           屏幕区域（BitBlt + CAPTUREBLT，分层窗口也能拍到）

分层窗口（-transparentcolor / -alpha 的 Toplevel）必须用 grab_screen，
而且要先把透明关掉，否则四个角是透明键色。见 OverlayBar.set_transparent()。
"""
from __future__ import annotations

import ctypes
import struct
import zlib
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

user32.GetWindowDC.restype = wintypes.HDC
user32.GetParent.restype = wintypes.HWND
user32.GetParent.argtypes = [wintypes.HWND]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.GetDC.restype = wintypes.HDC
user32.GetDC.argtypes = [wintypes.HWND]
gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int,
                         wintypes.DWORD]
gdi32.BitBlt.restype = wintypes.BOOL
SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000   # 带上分层窗口（悬浮条就是分层窗口，窄不带它抓不到）


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long),
                ("biHeight", ctypes.c_long), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


def grab(hwnd: int, width: int, height: int) -> bytes:
    """返回 BGRA 像素（自上而下）。"""
    hwnd = int(hwnd)
    parent = user32.GetParent(hwnd)
    if parent:
        hwnd = parent
    hdc = user32.GetWindowDC(hwnd)
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, width, height)
    old = gdi32.SelectObject(mem, bmp)
    user32.PrintWindow(hwnd, mem, 2)
    header = BITMAPINFOHEADER()
    header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    header.biWidth = width
    header.biHeight = -height          # 负：自上而下
    header.biPlanes = 1
    header.biBitCount = 32
    header.biCompression = 0
    buffer = ctypes.create_string_buffer(width * height * 4)
    gdi32.GetDIBits(mem, bmp, 0, height, buffer, ctypes.byref(header), 0)
    gdi32.SelectObject(mem, old)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(hwnd, hdc)
    return buffer.raw


def chunk(tag: bytes, data: bytes) -> bytes:
    """PNG 分块：长度 + 类型 + 数据 + CRC。"""
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def write_png(path: str, width: int, height: int, bgra: bytes) -> str:
    rows = bytearray()
    stride = width * 4
    for y in range(height):
        rows.append(0)                                  # filter: none
        line = bgra[y * stride:(y + 1) * stride]
        rgb = bytearray(width * 3)
        for x in range(width):
            b, g, r = line[x * 4], line[x * 4 + 1], line[x * 4 + 2]
            rgb[x * 3:x * 3 + 3] = bytes((r, g, b))
        rows += rgb

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(rows), 6))
           + chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(png)
    return path


def capture(hwnd: int, width: int, height: int, out: str) -> str:
    return write_png(out, width, height, grab(hwnd, width, height))


def grab_screen(x: int, y: int, width: int, height: int) -> bytes:
    """从屏幕抓一块（分层/透明窗口也能抓到，PrintWindow 抓不到它们）。"""
    screen = user32.GetDC(0)
    mem = gdi32.CreateCompatibleDC(screen)
    bmp = gdi32.CreateCompatibleBitmap(screen, width, height)
    old = gdi32.SelectObject(mem, bmp)
    gdi32.BitBlt(mem, 0, 0, width, height, screen, int(x), int(y),
                 SRCCOPY | CAPTUREBLT)
    header = BITMAPINFOHEADER()
    header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    header.biWidth = width
    header.biHeight = -height
    header.biPlanes = 1
    header.biBitCount = 32
    header.biCompression = 0
    buffer = ctypes.create_string_buffer(width * height * 4)
    gdi32.GetDIBits(mem, bmp, 0, height, buffer, ctypes.byref(header), 0)
    gdi32.SelectObject(mem, old)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(0, screen)
    return buffer.raw


def capture_screen(hwnd_info: tuple[int, int, int], out: str) -> str:
    x, y, (w, h) = hwnd_info
    return write_png(out, w, h, grab_screen(x, y, w, h))


def _round_alpha(x: int, y: int, width: int, height: int, radius: int) -> int:
    """圆角遮罩：离最近圆心超过半径就透明，边缘 1 px 做一点羽化。"""
    r = radius
    cx = min(max(x, r), width - 1 - r)
    cy = min(max(y, r), height - 1 - r)
    dx, dy = x - cx, y - cy
    dist = (dx * dx + dy * dy) ** 0.5
    if dist <= r - 0.5:
        return 255
    if dist >= r + 0.5:
        return 0
    return int(round(255 * (r + 0.5 - dist)))


def write_png_rgba(path: str, width: int, height: int, bgra: bytes,
                   radius: int = 0) -> str:
    """带 alpha 的 PNG；radius>0 时四角裁成圆角（透明）。

    悬浮条截图用：屏幕上它是圆的，GDI 抓下来却是方图 —— 这里按几何补上 alpha，
    README 里的图放到任何底色上都是圆角。
    """
    rows = bytearray()
    for y in range(height):
        rows.append(0)                      # 每行的 filter type
        base = y * width * 4
        for x in range(width):
            i = base + x * 4
            b, g, r = bgra[i], bgra[i + 1], bgra[i + 2]
            a = _round_alpha(x, y, width, height, radius) if radius > 0 else 255
            rows += bytes((r, g, b, a))
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(rows), 6))
           + chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(png)
    return path


def capture_screen_rounded(info: tuple[int, int, int], out: str, radius: int) -> str:
    """抓一块屏幕区域并按 radius 切圆角（带 alpha）。"""
    x, y, (w, h) = info
    return write_png_rgba(out, w, h, grab_screen(x, y, w, h), radius)
