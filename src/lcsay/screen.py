"""抓屏：GDI BitBlt，不依赖 Pillow / mss / dxcam。Linux 的在 `linux/screen.py`。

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
import logging
import sys
from collections.abc import Callable, Collection
from ctypes import wintypes
from typing import TYPE_CHECKING

import numpy as np

from .window_capture import WindowStream, borderless

if TYPE_CHECKING:
    from .linux.screen import WindowGrabber as LinuxGrabber

log = logging.getLogger("screen")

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


class _CursorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hCursor", ctypes.c_void_p), ("ptScreenPos", wintypes.POINT)]


#: 藏起来的鼠标离窗口中心这么近（像素），就当是被游戏锁住的
LOCKED_PX = 40


#: 这个系统上能不能截屏；不能时 `grab` 一律返回 None
CAN_GRAB = sys.platform in ("win32", "linux")


def cursor_free() -> bool:
    """鼠标能不能随便指：转视角时游戏把它藏起来、锁在窗口正中，那时不算。

    只看「藏没藏」不够：有的游戏打开菜单后自己画一个箭头，系统的指针一直是藏着的。
    """
    if sys.platform != "win32":
        return True
    user32 = ctypes.windll.user32
    info = _CursorInfo()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetCursorInfo(ctypes.byref(info)):
        return False
    if info.flags & 1 and info.hCursor:
        return True
    user32.GetForegroundWindow.restype = wintypes.HWND
    rect = wintypes.RECT()
    if not user32.GetWindowRect(wintypes.HWND(user32.GetForegroundWindow()), ctypes.byref(rect)):
        return False
    return _off_center((info.ptScreenPos.x, info.ptScreenPos.y),
                       (rect.left, rect.top, rect.right, rect.bottom))


def _off_center(at: tuple[int, int], box: tuple[int, int, int, int]) -> bool:
    return max(abs(at[0] - (box[0] + box[2]) / 2),
               abs(at[1] - (box[1] + box[3]) / 2)) > LOCKED_PX


def virtual_screen() -> tuple[int, int, int, int]:
    """整个虚拟屏幕的 (左, 上, 宽, 高)。多显示器时左/上可能是负数。问不到时宽高是 0。"""
    if sys.platform == "linux":
        from .linux import x11

        return x11.screen_area()
    if sys.platform != "win32":
        return 0, 0, 0, 0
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
    if sys.platform == "linux":
        from .linux import screen as linux_screen

        return linux_screen.region(box)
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


PW_CLIENTONLY = 1
PW_RENDERFULLCONTENT = 2
#: 系统连着这么多次给不出窗口的画面，就不再问它，直接用别的办法
SYSTEM_TRIES = 3


def _window_api() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    """窗口句柄要按指针传，单独开一份带类型声明的，不动 `grab` 用的那份。"""
    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    handle = ctypes.c_void_p
    user32.GetClientRect.argtypes = [handle, ctypes.POINTER(wintypes.RECT)]
    user32.IsIconic.argtypes = user32.IsWindowVisible.argtypes = [handle]
    user32.IsHungAppWindow.argtypes = [handle]
    user32.GetWindowThreadProcessId.argtypes = [handle, ctypes.POINTER(wintypes.DWORD)]
    user32.GetForegroundWindow.argtypes, user32.GetForegroundWindow.restype = [], handle
    user32.ClientToScreen.argtypes = [handle, ctypes.POINTER(wintypes.POINT)]
    user32.GetDC.argtypes, user32.GetDC.restype = [handle], handle
    user32.ReleaseDC.argtypes = [handle, handle]
    user32.PrintWindow.argtypes = [handle, handle, wintypes.UINT]
    gdi32.CreateCompatibleDC.argtypes, gdi32.CreateCompatibleDC.restype = [handle], handle
    gdi32.CreateDIBSection.argtypes = [handle, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
                                       ctypes.POINTER(handle), handle, wintypes.DWORD]
    gdi32.CreateDIBSection.restype = handle
    gdi32.SelectObject.argtypes, gdi32.SelectObject.restype = [handle, handle], handle
    gdi32.BitBlt.argtypes = [handle, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             handle, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    gdi32.DeleteObject.argtypes = gdi32.DeleteDC.argtypes = [handle]
    return user32, gdi32


def window_of(pids: Collection[int]) -> int | None:
    """这些进程开的窗口里最大、看得见的那扇。最小化时没有画面，也返回 None。"""
    if sys.platform == "linux":
        from .linux import screen as linux_screen

        return linux_screen.window_of(pids)
    user32, _gdi32 = _window_api()
    found: list[tuple[int, int]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p)
    def each(hwnd, _param):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value in pids and user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
            rect = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rect))
            if rect.right >= 320 and rect.bottom >= 200:
                found.append((rect.right * rect.bottom, int(hwnd)))
        return True

    user32.EnumWindows(each, None)
    return max(found)[1] if found else None


class WindowGrabber:
    """抓一扇窗口现在的画面。

    先请系统给（`window_capture`）：有没有边框、被不被挡着都有，也只有这扇窗口自己的画面。
    给不了再用老办法：窗口在最前面就抄屏幕上那一块，盖在上面的字幕会一起进来；不在最前面、
    有一截在屏幕外，就向窗口要。Windows 10 会在请系统抓的窗口四周画黄框，去不掉，
    所以那里反过来：老办法都不行才请系统给。

    画面都留着反复用、直接当数组读，不每次新建。
    """

    def __init__(self) -> None:
        self._user32, self._gdi32 = _window_api()
        self._size = (0, 0)
        self._bitmap: int | None = None
        self._view = np.zeros((0, 0, 4), dtype=np.uint8)
        self._stream = WindowStream()
        self._refused = 0                       # 系统连着几次没给
        self.how = ""                           # 上一次是怎么抓的、为什么没抓到，写日志用

    def grab(self, hwnd: int) -> np.ndarray | None:
        """（高, 宽, 4；BGRA）。**下一次抓之前有效**，要留着就自己拷一份。
        拿不到或是一片纯色返回 None。"""
        rect = wintypes.RECT()
        self.how = "没有窗口"
        if (not self._user32.GetClientRect(hwnd, ctypes.byref(rect))
                or rect.right < 8 or rect.bottom < 8):
            return None
        if borderless():
            frame = self._from_system(hwnd)
            return self._by_hand(hwnd, rect.right, rect.bottom) if frame is None else frame
        frame = self._by_hand(hwnd, rect.right, rect.bottom)
        if frame is None:
            return self._from_system(hwnd)
        self._stream.close()                    # 用不着了，黄框也跟着消失
        return frame

    def _from_system(self, hwnd: int) -> np.ndarray | None:
        if self._refused >= SYSTEM_TRIES:
            return None
        why = "没有新画面"
        try:
            frame = self._stream.grab(hwnd)
        except OSError as exc:
            frame, why = None, str(exc)
            self._stream.close()                # 显卡重置过的话要从头来
        if frame is None:
            self._refused += 1
            if self._refused == SYSTEM_TRIES:
                log.info("系统给不了窗口画面，改用别的办法：%s", why)
            return None
        self._refused = 0
        if blank(frame):                       # 游戏在加载时本来就是一片黑
            return None
        self.how = "系统给的"
        return frame

    def _by_hand(self, hwnd: int, width: int, height: int) -> np.ndarray | None:
        if not self._canvas(width, height):
            return None
        corner = self._in_front(hwnd, width, height)
        if corner is not None and self._draw(lambda dc: self._copy_screen(dc, *corner)):
            self.how = "抄屏幕"
            return self._view
        if self._user32.IsHungAppWindow(hwnd):  # 对方卡住了：PrintWindow 会一直等到它恢复
            self.how = "窗口没有响应"
            return None
        if self._draw(lambda dc: self._user32.PrintWindow(
                hwnd, dc, PW_CLIENTONLY | PW_RENDERFULLCONTENT)):
            self.how = "向窗口要"
            return self._view
        self.how = "要来的是空画面"
        return None

    def _in_front(self, hwnd: int, width: int, height: int) -> tuple[int, int] | None:
        """窗口在最前面、整个都在屏幕里：返回画面左上角在屏幕上的位置，否则返回 None。"""
        corner = wintypes.POINT()
        if (self._user32.GetForegroundWindow() != hwnd
                or not self._user32.ClientToScreen(hwnd, ctypes.byref(corner))):
            return None
        left, top, wide, high = virtual_screen()
        inside = (left <= corner.x and corner.x + width <= left + wide
                  and top <= corner.y and corner.y + height <= top + high)
        return (corner.x, corner.y) if inside else None

    def _copy_screen(self, dc: int, left: int, top: int) -> bool:
        screen = self._user32.GetDC(None)
        if not screen:
            return False
        try:
            return bool(self._gdi32.BitBlt(dc, 0, 0, *self._size, screen, left, top, SRCCOPY))
        finally:
            self._user32.ReleaseDC(None, screen)

    def _draw(self, paint: Callable[[int], object]) -> bool:
        """让 `paint` 往画布上画。没画成、或者画出来是一片纯色返回 False。"""
        dc = self._gdi32.CreateCompatibleDC(None)       # 归建它的线程所有，不能留到下次
        if not dc:
            return False
        self._view[::16, ::16, :3] = 0          # 说画了其实没画的，留着的是上一张：清掉才看得出来
        try:
            before = self._gdi32.SelectObject(dc, self._bitmap)
            drawn = paint(dc)
            self._gdi32.GdiFlush()
            self._gdi32.SelectObject(dc, before)
        finally:
            self._gdi32.DeleteDC(dc)
        return bool(drawn) and not blank(self._view)

    def _canvas(self, width: int, height: int) -> bool:
        if self._bitmap is not None and self._size == (width, height):
            return True
        self._drop_canvas()
        info, bits = BITMAPINFO(), ctypes.c_void_p()
        info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        info.bmiHeader.biWidth, info.bmiHeader.biHeight = width, -height
        info.bmiHeader.biPlanes, info.bmiHeader.biBitCount = 1, 32
        self._bitmap = self._gdi32.CreateDIBSection(None, ctypes.byref(info), DIB_RGB_COLORS,
                                                    ctypes.byref(bits), None, 0)
        if not self._bitmap or not bits.value:
            self._bitmap = None
            return False
        memory = (ctypes.c_uint8 * (width * height * 4)).from_address(bits.value)
        self._view = np.frombuffer(memory, dtype=np.uint8).reshape(height, width, 4)
        self._size = (width, height)
        return True

    def close(self) -> None:
        """不抓了，放掉占着的内存（2560×1440 一张约 14 MB）。之前给出去的画面不能再用。"""
        self._stream.close()
        self._refused = 0
        self._drop_canvas()

    def _drop_canvas(self) -> None:
        bitmap, self._bitmap = self._bitmap, None
        self._view = np.zeros((0, 0, 4), dtype=np.uint8)
        if bitmap:
            self._gdi32.DeleteObject(bitmap)


def window_grabber() -> WindowGrabber | LinuxGrabber:
    if sys.platform == "linux":
        from .linux.screen import WindowGrabber as Linux

        return Linux()
    return WindowGrabber()


def blank(frame: np.ndarray) -> bool:
    """是不是一片纯色：没画成，或者游戏还在加载。隔着点看就够了。"""
    return int(np.ptp(frame[::16, ::16, :3])) < 4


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
