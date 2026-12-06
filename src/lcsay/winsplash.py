"""Windows 原生启动画面：赶在导入 Qt 之前出现，LCSAY 图标在屏幕中间一块块拼出来。

双击之后最慢的一段是装载 Python、Qt 和界面模块，Qt 画的启动画面得等这些都导完才出得来。
这里只用 ctypes，自己开一个线程画：

1. 圆角底弹出来，麦克风从下面长上来，头显落下来戴上，托架弧线像一笔画出来，最后冒出气泡
   尾巴（几何照搬 `assets/brand/lcsay-icon.svg`）；
2. 拼好之后头显上那道横条一下下亮起，像在说话，一直到主窗口画好；
3. `close()` 时淡出，主窗口同时在它上面淡入。

图标是浮在桌面上的（逐像素透明的分层窗口），不置顶、不占任务栏。

主线程导入 PySide、建主窗口时会攥着 GIL 一两百毫秒，这时画面线程插不上手。动画的钟一次
最多走 `MAX_STEP_MS`：卡住时动画停在原地，接着往下播，不会一下跳过一大截。拼好的部件画进
一张底图，每帧只重画正在动的那一两块，调用少，抢 GIL 的次数也少。
"""

from __future__ import annotations

import ctypes
import math
import os
import sys
import threading
import time
from ctypes import wintypes

from .boot import process_age_ms

ICON = 144                      # 图标边长，逻辑像素
MARGIN = 16                     # 四周留白：弹出时会稍微放大越界
#: 主线程最多等这么久等画面出来，过了就当它挂不上，换 Qt 版
SHOW_WAIT_S = 1.0
FRAME_MS = 16
MAX_STEP_MS = 34
STALL_MS = 80
FADE_MS = 180
#: 第一帧从动画的这一刻开始画：一出来就看得见底座，不是一块透明
FIRST_FRAME_MS = 80
#: 画面挂着时把 GIL 的切换间隔调小，画面线程排队等 GIL 的时间短一些
SWITCH_INTERVAL_S = 0.001

#: 拼图标的时间轴（毫秒，从画面出现算起），按图层从下到上。打包版画面约 0.25 s 出现，
#: 建主窗口时（约 0.9 s 起）主线程会攥着 GIL 卡住它两三百毫秒：拼图标要赶在那之前播完，
#: 卡顿落到后面横条一闪一闪的阶段，本来就有停顿，看不出来
SPANS = {
    "base": (0, 220),           # 圆角底弹出
    "mic": (90, 320),           # 麦克风从下面长上来
    "visor": (220, 450),        # 头显落下来戴上
    "holder": (340, 580),       # 托架弧线一笔画出来
    "tail": (400, 620),         # 托架画到左下角时，气泡尾巴从它里面甩出来
}
PARTS = tuple(SPANS)
#: 气泡尾巴：根部两点埋在托架的白色笔画里不动，尖端从 TAIL_ROOT 往外伸、往外甩
TAIL_ROOT = (190.0, 350.0)
TAIL_SWING = -16.0                              # 度：一开始往托架那边多拧一点，伸出时甩开
ASSEMBLED_MS = max(end for _start, end in SPANS.values())
#: 拼好之后横条「说话」：每个周期亮两下
PULSE_FROM = ASSEMBLED_MS + 100
PULSE_PERIOD = 1500
PULSE_BEATS = ((0, 260), (330, 260))

DARK = 0xFF17212B
BLUE = 0xFF4DA3FF
WHITE = 0xFFF3F7FB
BLUE_LIT = 0xFFCFE6FF

_WS_POPUP = 0x80000000
_WS_EX_LAYERED = 0x00080000
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_TRANSPARENT = 0x00000020
# 鼠标穿透（WS_EX_TRANSPARENT）：系统对窗口做命中测试、问光标时，是给窗口所在线程发**同步**消息，
# 该线程没空应答（主线程占着 GIL 导入 Qt 的那几百毫秒里，这个 Python 线程拿不到 GIL）就会显示
# 「忙」的转圈光标。穿透后系统根本不来问这个线程，光标就是下面窗口的，画面也不需要接收鼠标。
_EX_STYLE = _WS_EX_LAYERED | _WS_EX_TOOLWINDOW | _WS_EX_TRANSPARENT
_SW_SHOWNORMAL = 1
_WM_USER = 0x0400
_WM_QUIT = 0x0012
_WM_FADE = 0x8001               # WM_APP + 1：开始淡出
_PM_NOREMOVE = 0
_PM_REMOVE = 1
_QS_ALLINPUT = 0x04FF
_ULW_ALPHA = 0x02
_AC_SRC_ALPHA = 0x01
_MONITOR_DEFAULTTOPRIMARY = 1
_DPI_PER_MONITOR_V2 = -4
_PIXEL_FORMAT_32BPP_PARGB = 0x000E200B
_SMOOTHING_ANTIALIAS = 4
_PIXEL_OFFSET_HALF = 4
_ROUND = 2                      # LineCapRound / DashCapRound / LineJoinRound


# ---------- 动画（纯计算，方便测） ----------
def _progress(t: float, span: tuple[int, int]) -> float:
    start, end = span
    return min(1.0, max(0.0, (t - start) / (end - start)))


def _ease_out(p: float) -> float:
    return 1 - (1 - p) ** 3


def _ease_back(p: float, k: float = 1.70158) -> float:
    """冲过头一点再回来。"""
    q = p - 1
    return 1 + (k + 1) * q ** 3 + k * q ** 2


def pose(t: float) -> dict[str, tuple[float, ...]]:
    """t 毫秒时还没拼好的部件各是什么样；还没开始的不在里面。都用 SVG 里的坐标单位。"""
    out: dict[str, tuple[float, ...]] = {}
    for name in PARTS:
        span = SPANS[name]
        if t < span[0]:
            continue
        p = _progress(t, span)
        if name == "base":                      # (缩放, 不透明度)
            out[name] = (0.6 + 0.4 * _ease_back(p), _ease_out(min(1.0, p * 1.6)))
        elif name == "mic":                     # (高度,)
            out[name] = (236 * _ease_back(p, 1.2),)
        elif name == "visor":                   # (往上偏多少, 不透明度)
            out[name] = (-80 * (1 - _ease_back(p)), _ease_out(min(1.0, p * 2)))
        elif name == "holder":                  # (画到几成,)
            out[name] = (_ease_out(p),)
        else:                                   # tail：(伸出几成, 还差多少角度没甩到位)
            out[name] = (_ease_back(p, 1.6), TAIL_SWING * (1 - _ease_out(p)))
    return out


FINAL_POSE = pose(ASSEMBLED_MS)


def pulse(t: float) -> float:
    """横条亮到几成（0~1）。"""
    if t < PULSE_FROM:
        return 0.0
    u = (t - PULSE_FROM) % PULSE_PERIOD
    for start, length in PULSE_BEATS:
        if start <= u < start + length:
            return math.sin(math.pi * (u - start) / length)
    return 0.0


# ---------- 仿射变换：(a, b, c, d, e, f)，x' = a·x + c·y + e，y' = b·x + d·y + f ----------
Matrix = tuple[float, float, float, float, float, float]


def _mul(m: Matrix, n: Matrix) -> Matrix:
    """先 n 后 m。"""
    return (m[0] * n[0] + m[2] * n[1], m[1] * n[0] + m[3] * n[1],
            m[0] * n[2] + m[2] * n[3], m[1] * n[2] + m[3] * n[3],
            m[0] * n[4] + m[2] * n[5] + m[4], m[1] * n[4] + m[3] * n[5] + m[5])


def _chain(*ms: Matrix) -> Matrix:
    out: Matrix = (1, 0, 0, 1, 0, 0)
    for m in ms:
        out = _mul(out, m)
    return out


def _move(x: float, y: float) -> Matrix:
    return (1, 0, 0, 1, x, y)


def _scale(sx: float, sy: float | None = None) -> Matrix:
    return (sx, 0, 0, sx if sy is None else sy, 0, 0)


def _about(x: float, y: float, sx: float, sy: float | None = None) -> Matrix:
    return _chain(_move(x, y), _scale(sx, sy), _move(-x, -y))


#: SVG 里 <g> 的变换：麦克风、头显、托架、尾巴都在这组里
GROUP = _chain(_move(256, 256), _scale(0.7692), _move(-256, -255))
#: 头显外壳自己的变换
VISOR = _chain(_move(256, 172), _scale(0.58, 0.42), _move(-256, -246))
HOLDER_ARC = math.pi * 128 / 2                  # 托架半边弧长
HOLDER_HALF = HOLDER_ARC + 14                   # 加上两头竖着的一小段


def _alpha(color: int, alpha: float) -> int:
    return (round(max(0.0, min(1.0, alpha)) * 255) << 24) | (color & 0xFFFFFF)


def _mix(a: int, b: int, p: float) -> int:
    out = 0xFF000000
    for shift in (16, 8, 0):
        ca, cb = (a >> shift) & 0xFF, (b >> shift) & 0xFF
        out |= round(ca + (cb - ca) * p) << shift
    return out


# ---------- Win32 / GDI+ ----------
class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class _BlendFunction(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class _GdiplusStartupInput(ctypes.Structure):
    _fields_ = [("GdiplusVersion", ctypes.c_uint32), ("DebugEventCallback", ctypes.c_void_p),
                ("SuppressBackgroundThread", wintypes.BOOL),
                ("SuppressExternalCodecs", wintypes.BOOL)]


def _bind(dll, name: str, restype, *argtypes):
    fn = getattr(dll, name)
    fn.restype = restype
    fn.argtypes = list(argtypes)
    return fn


class _Win32:
    """用到的 Win32 / GDI+ 函数，按 64 位句柄声明好参数类型。"""

    def __init__(self) -> None:
        u = ctypes.WinDLL("user32")
        g = ctypes.WinDLL("gdi32")
        k = ctypes.WinDLL("kernel32")
        p = ctypes.WinDLL("gdiplus")
        h, hwnd, i, uint, dword = (wintypes.HANDLE, wintypes.HWND, ctypes.c_int, wintypes.UINT,
                                   wintypes.DWORD)
        vp, f, argb = ctypes.c_void_p, ctypes.c_float, ctypes.c_uint32
        out = ctypes.POINTER(ctypes.c_void_p)
        msg = ctypes.POINTER(wintypes.MSG)
        self.MonitorFromPoint = _bind(u, "MonitorFromPoint", h, wintypes.POINT, dword)
        self.GetMonitorInfoW = _bind(u, "GetMonitorInfoW", wintypes.BOOL, h,
                                     ctypes.POINTER(_MonitorInfo))
        self.GetDC = _bind(u, "GetDC", h, hwnd)
        self.ReleaseDC = _bind(u, "ReleaseDC", i, hwnd, h)
        self.CreateWindowExW = _bind(u, "CreateWindowExW", hwnd, dword, wintypes.LPCWSTR,
                                     wintypes.LPCWSTR, dword, i, i, i, i, hwnd, h, h, vp)
        self.DestroyWindow = _bind(u, "DestroyWindow", wintypes.BOOL, hwnd)
        self.ShowWindow = _bind(u, "ShowWindow", wintypes.BOOL, hwnd, i)
        self.UpdateLayeredWindow = _bind(
            u, "UpdateLayeredWindow", wintypes.BOOL, hwnd, h, ctypes.POINTER(wintypes.POINT),
            ctypes.POINTER(wintypes.SIZE), h, ctypes.POINTER(wintypes.POINT), dword,
            ctypes.POINTER(_BlendFunction), dword)
        self.PeekMessageW = _bind(u, "PeekMessageW", wintypes.BOOL, msg, hwnd, uint, uint, uint)
        self.TranslateMessage = _bind(u, "TranslateMessage", wintypes.BOOL, msg)
        self.DispatchMessageW = _bind(u, "DispatchMessageW", ctypes.c_ssize_t, msg)
        self.PostThreadMessageW = _bind(u, "PostThreadMessageW", wintypes.BOOL, dword, uint,
                                        wintypes.WPARAM, wintypes.LPARAM)
        self.MsgWaitForMultipleObjects = _bind(u, "MsgWaitForMultipleObjects", dword, dword,
                                               vp, wintypes.BOOL, dword, dword)
        try:                                    # Windows 10 1607 起才有
            self.SetThreadDpiAwarenessContext = _bind(u, "SetThreadDpiAwarenessContext", h, h)
        except AttributeError:
            self.SetThreadDpiAwarenessContext = None
        self.CreateCompatibleDC = _bind(g, "CreateCompatibleDC", h, h)
        self.CreateDIBSection = _bind(g, "CreateDIBSection", h, h,
                                      ctypes.POINTER(_BitmapInfoHeader), uint, out, h, dword)
        self.SelectObject = _bind(g, "SelectObject", h, h, h)
        self.DeleteDC = _bind(g, "DeleteDC", wintypes.BOOL, h)
        self.DeleteObject = _bind(g, "DeleteObject", wintypes.BOOL, h)
        self.GetCurrentThreadId = _bind(k, "GetCurrentThreadId", dword)
        self.GdiplusStartup = _bind(p, "GdiplusStartup", i, ctypes.POINTER(ctypes.c_size_t),
                                    ctypes.POINTER(_GdiplusStartupInput), vp)
        self.GdiplusShutdown = _bind(p, "GdiplusShutdown", None, ctypes.c_size_t)
        self.GdipCreateBitmapFromScan0 = _bind(p, "GdipCreateBitmapFromScan0", i, i, i, i, i,
                                               vp, out)
        self.GdipGetImageGraphicsContext = _bind(p, "GdipGetImageGraphicsContext", i, vp, out)
        self.GdipDisposeImage = _bind(p, "GdipDisposeImage", i, vp)
        self.GdipDeleteGraphics = _bind(p, "GdipDeleteGraphics", i, vp)
        self.GdipSetSmoothingMode = _bind(p, "GdipSetSmoothingMode", i, vp, i)
        self.GdipSetPixelOffsetMode = _bind(p, "GdipSetPixelOffsetMode", i, vp, i)
        self.GdipFlush = _bind(p, "GdipFlush", i, vp, i)
        self.GdipCreateMatrix2 = _bind(p, "GdipCreateMatrix2", i, f, f, f, f, f, f, out)
        self.GdipSetMatrixElements = _bind(p, "GdipSetMatrixElements", i, vp, f, f, f, f, f, f)
        self.GdipDeleteMatrix = _bind(p, "GdipDeleteMatrix", i, vp)
        self.GdipSetWorldTransform = _bind(p, "GdipSetWorldTransform", i, vp, vp)
        self.GdipCreateSolidFill = _bind(p, "GdipCreateSolidFill", i, argb, out)
        self.GdipSetSolidFillColor = _bind(p, "GdipSetSolidFillColor", i, vp, argb)
        self.GdipDeleteBrush = _bind(p, "GdipDeleteBrush", i, vp)
        self.GdipCreatePen1 = _bind(p, "GdipCreatePen1", i, argb, f, i, out)
        self.GdipSetPenLineCap197819 = _bind(p, "GdipSetPenLineCap197819", i, vp, i, i, i)
        self.GdipSetPenLineJoin = _bind(p, "GdipSetPenLineJoin", i, vp, i)
        self.GdipDeletePen = _bind(p, "GdipDeletePen", i, vp)
        self.GdipCreatePath = _bind(p, "GdipCreatePath", i, i, out)
        self.GdipResetPath = _bind(p, "GdipResetPath", i, vp)
        self.GdipDeletePath = _bind(p, "GdipDeletePath", i, vp)
        self.GdipClosePathFigure = _bind(p, "GdipClosePathFigure", i, vp)
        self.GdipAddPathLine = _bind(p, "GdipAddPathLine", i, vp, f, f, f, f)
        self.GdipAddPathArc = _bind(p, "GdipAddPathArc", i, vp, f, f, f, f, f, f)
        self.GdipAddPathBezier = _bind(p, "GdipAddPathBezier", i, vp, f, f, f, f, f, f, f, f)
        self.GdipFillPath = _bind(p, "GdipFillPath", i, vp, vp, vp)
        self.GdipDrawPath = _bind(p, "GdipDrawPath", i, vp, vp, vp)


def _monitor_dpi(monitor) -> int:
    try:
        shcore = ctypes.WinDLL("shcore")
        x, y = wintypes.UINT(), wintypes.UINT()
        if shcore.GetDpiForMonitor(wintypes.HANDLE(monitor), 0, ctypes.byref(x),
                                   ctypes.byref(y)) == 0 and x.value:
            return int(x.value)
    except (OSError, AttributeError):
        pass
    return 96


def _new(api_call, *args) -> ctypes.c_void_p:
    """调一个「最后一个参数是输出指针」的 GDI+ 函数，返回造出来的对象。"""
    handle = ctypes.c_void_p()
    status = api_call(*args, ctypes.byref(handle))
    if status != 0 or not handle:
        raise OSError(f"GDI+ 返回 {status}")
    return handle


class _Canvas:
    """一张 32 位预乘透明度的画布，GDI+ 直接画进这块内存。"""

    def __init__(self, api: _Win32, size: int, dib: bool) -> None:
        self.api, self.size = api, size
        self.nbytes = size * size * 4
        self.dc = self.bitmap = self._old = None
        if dib:                                 # 要交给 UpdateLayeredWindow 的那张得是 DIB
            header = _BitmapInfoHeader(biSize=ctypes.sizeof(_BitmapInfoHeader), biWidth=size,
                                       biHeight=-size, biPlanes=1, biBitCount=32)
            bits = ctypes.c_void_p()
            self.dc = api.CreateCompatibleDC(None)
            self.bitmap = api.CreateDIBSection(self.dc, ctypes.byref(header), 0,
                                               ctypes.byref(bits), None, 0)
            if not self.dc or not self.bitmap or not bits.value:
                raise OSError("CreateDIBSection 失败")
            self._old = api.SelectObject(self.dc, self.bitmap)
            self.address = bits.value
        else:
            self._buffer = (ctypes.c_ubyte * self.nbytes)()
            self.address = ctypes.addressof(self._buffer)
        self.image = _new(api.GdipCreateBitmapFromScan0, size, size, size * 4,
                          _PIXEL_FORMAT_32BPP_PARGB, ctypes.c_void_p(self.address))
        self.graphics = _new(api.GdipGetImageGraphicsContext, self.image)
        api.GdipSetSmoothingMode(self.graphics, _SMOOTHING_ANTIALIAS)
        api.GdipSetPixelOffsetMode(self.graphics, _PIXEL_OFFSET_HALF)

    def free(self) -> None:
        api = self.api
        api.GdipDeleteGraphics(self.graphics)
        api.GdipDisposeImage(self.image)
        if self.dc:
            api.SelectObject(self.dc, self._old)
            api.DeleteObject(self.bitmap)
            api.DeleteDC(self.dc)


class _IconPainter:
    """照 SVG 的几何一块块画图标。路径、画刷建一次反复用。"""

    def __init__(self, api: _Win32, device: Matrix) -> None:
        self.api, self.device = api, device
        self.matrix = _new(api.GdipCreateMatrix2, 1, 0, 0, 1, 0, 0)
        self.brush = _new(api.GdipCreateSolidFill, WHITE)
        self.pen = _new(api.GdipCreatePen1, WHITE, 46.0, 0)
        api.GdipSetPenLineCap197819(self.pen, _ROUND, _ROUND, _ROUND)
        api.GdipSetPenLineJoin(self.pen, _ROUND)
        self.base = self._path(lambda p: self._rounded(p, 32, 32, 448, 448, 104))
        self.visor = self._path(self._visor)
        self.stripe = self._path(lambda p: self._rounded(p, 209.6, 160.8, 92.8, 12.8, 6.4))
        self.scratch = self._path(lambda p: None)          # 每帧现画的形状（麦克风、托架）

    def free(self) -> None:
        api = self.api
        for path in (self.base, self.visor, self.stripe, self.scratch):
            api.GdipDeletePath(path)
        api.GdipDeletePen(self.pen)
        api.GdipDeleteBrush(self.brush)
        api.GdipDeleteMatrix(self.matrix)

    # ----- 路径 -----
    def _path(self, build) -> ctypes.c_void_p:
        path = _new(self.api.GdipCreatePath, 0)
        build(path)
        return path

    def _rounded(self, path, x: float, y: float, w: float, h: float, r: float) -> None:
        api, d = self.api, 2 * r
        api.GdipAddPathArc(path, x, y, d, d, 180, 90)
        api.GdipAddPathArc(path, x + w - d, y, d, d, 270, 90)
        api.GdipAddPathArc(path, x + w - d, y + h - d, d, d, 0, 90)
        api.GdipAddPathArc(path, x, y + h - d, d, d, 90, 90)
        api.GdipClosePathFigure(path)

    def _visor(self, path) -> None:
        """头显外壳：圆角矩形，下沿中间凹进去一块（鼻梁）。"""
        api = self.api
        api.GdipAddPathLine(path, 160, 136, 352, 136)
        api.GdipAddPathArc(path, 268, 136, 168, 168, 270, 90)
        api.GdipAddPathLine(path, 436, 220, 436, 272)
        api.GdipAddPathArc(path, 268, 188, 168, 168, 0, 90)
        api.GdipAddPathLine(path, 352, 356, 326, 356)
        api.GdipAddPathBezier(path, 326, 356, 290, 356, 288, 306, 256, 306)
        api.GdipAddPathBezier(path, 256, 306, 224, 306, 222, 356, 186, 356)
        api.GdipAddPathLine(path, 186, 356, 160, 356)
        api.GdipAddPathArc(path, 76, 188, 168, 168, 90, 90)
        api.GdipAddPathLine(path, 76, 272, 76, 220)
        api.GdipAddPathArc(path, 76, 136, 168, 168, 180, 90)
        api.GdipClosePathFigure(path)

    def _tail(self, path, reach: float, swing: float) -> None:
        """气泡尾巴：根部两点不动，尖端（含圆头的曲线）按伸出几成、甩的角度摆。
        SVG 里的二次曲线换成了三次。"""
        api = self.api
        kx, ky = TAIL_ROOT
        angle = math.radians(swing)
        cos, sin = math.cos(angle), math.sin(angle)

        def tip(x: float, y: float) -> tuple[float, float]:
            dx, dy = (x - kx) * reach, (y - ky) * reach
            return kx + dx * cos - dy * sin, ky + dx * sin + dy * cos

        b, c1, c2, e = tip(160, 440), tip(160, 450.667), tip(164.667, 452.667), tip(174, 446)
        api.GdipResetPath(path)
        api.GdipAddPathLine(path, 170, 340, *b)
        api.GdipAddPathBezier(path, *b, *c1, *c2, *e)
        api.GdipAddPathLine(path, *e, 296, 374)
        api.GdipClosePathFigure(path)

    # ----- 画 -----
    def _use(self, graphics, *ms: Matrix) -> None:
        m = _chain(self.device, *ms)
        self.api.GdipSetMatrixElements(self.matrix, *m)
        self.api.GdipSetWorldTransform(graphics, self.matrix)

    def _fill(self, graphics, path, color: int) -> None:
        self.api.GdipSetSolidFillColor(self.brush, color)
        self.api.GdipFillPath(graphics, self.brush, path)

    def part(self, graphics, name: str, state: tuple[float, ...]) -> None:
        api = self.api
        if name == "base":
            scale, alpha = state
            if alpha > 0:
                self._use(graphics, _about(256, 256, scale))
                self._fill(graphics, self.base, _alpha(DARK, alpha))
        elif name == "mic":
            height = state[0]
            if height >= 1:
                api.GdipResetPath(self.scratch)
                self._rounded(self.scratch, 192, 296 - height, 128, height,
                              min(64.0, height / 2))
                self._use(graphics, GROUP)
                self._fill(graphics, self.scratch, BLUE)
        elif name == "visor":
            dy, alpha = state
            if alpha > 0:
                self._use(graphics, GROUP, _move(0, dy), VISOR)
                self._fill(graphics, self.visor, _alpha(WHITE, alpha))
                self._use(graphics, GROUP, _move(0, dy))
                self._fill(graphics, self.stripe, _alpha(BLUE, alpha))
        elif name == "holder":
            self._holder(graphics, state[0])
        elif name == "tail":
            reach, swing = state
            if reach > 0.01:
                self._tail(self.scratch, reach, swing)
                self._use(graphics, GROUP)
                self._fill(graphics, self.scratch, WHITE)

    def _holder(self, graphics, done: float) -> None:
        """U 形托架从底部中间往两边同时画上去。"""
        api, path = self.api, self.scratch
        length = done * HOLDER_HALF
        sweep = math.degrees(min(length, HOLDER_ARC) / 128)
        if sweep < 0.2:
            return
        rise = max(0.0, length - HOLDER_ARC)
        api.GdipResetPath(path)
        if rise > 0:
            api.GdipAddPathLine(path, 128, 236 - rise, 128, 236)
        api.GdipAddPathArc(path, 128, 108, 256, 256, 90 + sweep, -2 * sweep)
        if rise > 0:
            api.GdipAddPathLine(path, 384, 236, 384, 236 - rise)
        self._use(graphics, GROUP)
        api.GdipDrawPath(graphics, self.pen, path)

    def pulse(self, graphics, amount: float) -> None:
        """横条亮起：颜色变浅、稍微变长变粗，盖在原来那条上。"""
        self._use(graphics, GROUP, _about(256, 167.2, 1 + 0.18 * amount, 1 + 0.12 * amount))
        self._fill(graphics, self.stripe, _mix(BLUE, BLUE_LIT, amount))


class NativeSplash:
    def __init__(self) -> None:
        #: 开始挂、画面出现时进程已经跑了多久（毫秒）；没出来是 None
        self.started_ms: float | None = None
        self.shown_ms: float | None = None
        #: 画了几帧、拼图标期间相邻两帧最长隔了多久（毫秒）：看主线程卡没卡住它
        self.frames = 0
        self.worst_gap_ms = 0.0
        #: 卡住超过 `STALL_MS` 的几次：(进程跑到第几 ms 恢复, 卡了多久 ms)
        self.stalls: list[tuple[float, float]] = []
        u = ctypes.WinDLL("user32")
        self._post_thread = _bind(u, "PostThreadMessageW", wintypes.BOOL, wintypes.DWORD,
                                  wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self._thread_id = 0
        self._closed = False
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="splash", daemon=True)

    def start(self) -> None:
        self.started_ms = process_age_ms()
        self._thread.start()

    def wait_shown(self, timeout: float) -> float | None:
        """等画面出来（或者画不出来）；返回 `shown_ms`。等的时候放开 GIL。"""
        self._ready.wait(timeout)
        return self.shown_ms

    def close(self, fade: bool = True) -> None:
        """收起：默认淡出。可以从任何线程调，调多次也没事。"""
        with self._lock:
            self._closed = True
            thread_id = self._thread_id
        if thread_id:
            self._post_thread(thread_id, _WM_FADE if fade else _WM_QUIT, 0, 0)

    # ---------- 画面线程 ----------
    def _run(self) -> None:
        api = None
        hwnd = 0
        token = ctypes.c_size_t(0)
        back = static = painter = None
        try:
            api = _Win32()
            message = wintypes.MSG()            # 先建好消息队列，别的线程才能给它发消息
            api.PeekMessageW(ctypes.byref(message), None, _WM_USER, _WM_USER, _PM_NOREMOVE)
            with self._lock:
                if self._closed:
                    return
                self._thread_id = api.GetCurrentThreadId()
            if api.SetThreadDpiAwarenessContext is not None:    # 高分屏上不发虚
                api.SetThreadDpiAwarenessContext(wintypes.HANDLE(_DPI_PER_MONITOR_V2))
            monitor = api.MonitorFromPoint(wintypes.POINT(0, 0), _MONITOR_DEFAULTTOPRIMARY)
            info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
            if not monitor or not api.GetMonitorInfoW(monitor, ctypes.byref(info)):
                return
            startup = _GdiplusStartupInput(GdiplusVersion=1)
            if api.GdiplusStartup(ctypes.byref(token), ctypes.byref(startup), None) != 0:
                return
            factor = _monitor_dpi(monitor) / 96
            size = round((ICON + 2 * MARGIN) * factor)
            back, static = _Canvas(api, size, dib=True), _Canvas(api, size, dib=False)
            device = _chain(_move(MARGIN * factor, MARGIN * factor),
                            _scale(ICON * factor / 448), _move(-32, -32))
            painter = _IconPainter(api, device)
            work = info.rcWork
            left = (work.left + work.right - size) // 2
            top = (work.top + work.bottom - size) // 2
            hwnd = api.CreateWindowExW(_EX_STYLE, "STATIC", "LCSAY",
                                       _WS_POPUP, left, top, size, size, None, None, None, None)
            if not hwnd:
                return
            animation = _Animation(api, hwnd, back, static, painter, (left, top))
            animation.render(FIRST_FRAME_MS, 255)
            with self._lock:
                if self._closed:                # 还没出来就已经不要了
                    return
            # 跟普通窗口一样显示并激活：双击启动的进程有前台权限，画面在最上面；
            # 主窗口出来时本进程还在前台，也能正常拿到焦点
            api.ShowWindow(hwnd, _SW_SHOWNORMAL)
            self.shown_ms = process_age_ms()
            self._ready.set()
            self._loop(api, animation)
        except Exception:                       # noqa: BLE001 - 画不出来就算了，退回 Qt 版
            pass
        finally:
            self._ready.set()
            if api is not None:
                if hwnd:
                    api.DestroyWindow(hwnd)
                for item in (painter, back, static):
                    if item is not None:
                        item.free()
                if token.value:
                    api.GdiplusShutdown(token)

    def _loop(self, api: _Win32, animation: _Animation) -> None:
        message = wintypes.MSG()
        clock = float(FIRST_FRAME_MS)
        last = time.perf_counter()
        fade_from: float | None = None
        while True:
            while api.PeekMessageW(ctypes.byref(message), None, 0, 0, _PM_REMOVE):
                if message.message == _WM_QUIT:
                    return
                if message.message == _WM_FADE:
                    if fade_from is None:
                        fade_from = clock
                    continue
                api.TranslateMessage(ctypes.byref(message))
                api.DispatchMessageW(ctypes.byref(message))
            now = time.perf_counter()
            gap = (now - last) * 1000
            last = now
            if clock < ASSEMBLED_MS and fade_from is None:
                self.worst_gap_ms = max(self.worst_gap_ms, gap)
            if gap > STALL_MS and fade_from is None:
                self.stalls.append((process_age_ms(), gap))
            clock += min(gap, MAX_STEP_MS)
            alpha = 255
            if fade_from is not None:
                p = (clock - fade_from) / FADE_MS
                if p >= 1:
                    return
                alpha = round(255 * (1 - _ease_out(p)))
            if animation.render(clock, alpha):
                self.frames += 1
            spent = (time.perf_counter() - now) * 1000
            api.MsgWaitForMultipleObjects(0, None, False, max(1, int(FRAME_MS - spent)),
                                          _QS_ALLINPUT)


class _Animation:
    """拼好的部件画进 `static`，每帧把它抄进 `back`，再补上还在动的部件。"""

    def __init__(self, api: _Win32, hwnd, back: _Canvas, static: _Canvas,
                 painter: _IconPainter, origin: tuple[int, int]) -> None:
        self.api, self.hwnd = api, hwnd
        self.back, self.static, self.painter = back, static, painter
        self.baked = 0                          # PARTS 里前几块已经画进 static
        self.last: tuple | None = None
        self.origin = wintypes.POINT(*origin)
        self.size = wintypes.SIZE(back.size, back.size)
        self.zero = wintypes.POINT(0, 0)
        self.blend = _BlendFunction(0, 0, 255, _AC_SRC_ALPHA)

    def render(self, t: float, alpha: int) -> bool:
        """画 t 毫秒时的样子；跟上一帧一样就不画。画了返回 True。"""
        api, painter = self.api, self.painter
        while self.baked < len(PARTS) and t >= SPANS[PARTS[self.baked]][1]:
            name = PARTS[self.baked]
            painter.part(self.static.graphics, name, FINAL_POSE[name])
            self.baked += 1
            api.GdipFlush(self.static.graphics, 1)
        moving = {name: state for name, state in pose(t).items()
                  if name in PARTS[self.baked:]}
        glow = round(pulse(t), 3)
        key = (self.baked, tuple(sorted(moving.items())), glow, alpha)
        if key == self.last:
            return False
        self.last = key
        ctypes.memmove(self.back.address, self.static.address, self.back.nbytes)
        for name in PARTS[self.baked:]:
            if name in moving:
                painter.part(self.back.graphics, name, moving[name])
        if glow > 0:
            painter.pulse(self.back.graphics, glow)
        api.GdipFlush(self.back.graphics, 1)
        self.blend.SourceConstantAlpha = alpha
        api.UpdateLayeredWindow(self.hwnd, None, ctypes.byref(self.origin),
                                ctypes.byref(self.size), self.back.dc, ctypes.byref(self.zero),
                                0, ctypes.byref(self.blend), _ULW_ALPHA)
        return True


_current: NativeSplash | None = None
_switch_interval: float | None = None


def show() -> bool:
    """开始挂启动画面（只在 Windows 上），不等它出来就返回，主线程接着去装载 Qt
    （先等画面出来再装 Qt，画面早约 0.1 秒、主窗口却晚差不多一样多，实测不合算）。
    开始了返回 True。"""
    global _current, _switch_interval
    platform = os.environ.get("QT_QPA_PLATFORM", "")
    if os.name != "nt" or platform.startswith(("offscreen", "minimal")):    # 冒烟、截图时不弹
        return False
    if _current is not None:
        return True
    try:
        splash = NativeSplash()
    except (OSError, AttributeError):
        return False
    _switch_interval = sys.getswitchinterval()
    sys.setswitchinterval(SWITCH_INTERVAL_S)
    splash.start()
    _current = splash
    return True


def wait_shown(timeout: float = SHOW_WAIT_S) -> float | None:
    """等原生启动画面出来，返回 `shown_ms()`。到时候还没出来（或者画失败了）就收掉它、返回 None，
    让调用方换 Qt 版。"""
    if _current is None:
        return None
    shown = _current.wait_shown(timeout)
    if shown is None:
        close(fade=False)
    return shown


def shown_ms() -> float | None:
    """原生启动画面出现时进程跑了多久（毫秒）；没出来（该用 Qt 版）是 None。"""
    return _current.shown_ms if _current is not None else None


def stats() -> tuple[int, float, float, list[tuple[float, float]]] | None:
    """(画了几帧, 拼图标期间相邻两帧最长隔了多久 ms, 进程跑到第几 ms 开始挂的,
    卡住的几次 [(进程跑到第几 ms 恢复, 卡了多久 ms)])；没有原生启动画面是 None。"""
    if _current is None:
        return None
    return (_current.frames, _current.worst_gap_ms, _current.started_ms or 0.0,
            list(_current.stalls))


def close(fade: bool = True) -> None:
    """收起启动画面，默认淡出（主窗口同时淡入）。"""
    global _switch_interval
    if _current is not None:
        _current.close(fade)
    if _switch_interval is not None:
        sys.setswitchinterval(_switch_interval)
        _switch_interval = None
