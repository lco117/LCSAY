"""Win32 窗口宿主：让 Tk 的顶层窗口变成**真**无边框窗口。

为什么不用 `overrideredirect`
------------------------------
Tk 在 Windows 上每次切换 `overrideredirect` 都会销毁并重建顶层 wrapper HWND
（实测：初始 1642222 → True 后 1707760 → False 后 1444672 → 再 True 后 1773296）。
窗口在系统眼里是"销毁了一个、又新建了一个"，于是：

- 任务栏按钮销毁重建（图标闪一下消失又出现）；
- Z-order、输入焦点、鼠标捕获、DWM 阴影/动画全部重置（"点回来先闪一下"）；
- 新 wrapper 的扩展样式被 Tk 整体重写，`WS_EX_APPWINDOW` / `WS_EX_TOOLWINDOW`
  每次都先被抹掉、再靠事后补丁补回来 —— 中间那几毫秒就是用户看到的抖动。

本模块的做法是让窗口**从头到尾保持同一个 HWND**，只改它非客户区的算法：

- `WM_NCCALCSIZE`：吃掉标题栏与边框。普通态客户区 = 整个窗口矩形；
  最大化态客户区 = 工作区。于是客户区恒等于窗口矩形，
  `wm geometry` 的语义与 overrideredirect 时一致，但窗口身份不变。
- `WM_GETMINMAXINFO`：最小跟踪尺寸跟随 Tk 的 `minsize`。

最小化 / 最大化 / 还原全部交给 `ShowWindow`，拖动与缩放用 `SetWindowPos`。
只依赖 ctypes，不需要 pywin32，也不要求打包时改 manifest。
"""

from __future__ import annotations

import ctypes
import logging
import os
import tkinter as tk

log = logging.getLogger("winhost")

IS_WIN = os.name == "nt"

# ---- Win32 常量 ----
_GWLP_WNDPROC = -4
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_APPWINDOW = 0x00040000

_WM_NCCALCSIZE = 0x0083
_WM_GETMINMAXINFO = 0x0024
_WM_ACTIVATE = 0x0006
_WA_INACTIVE = 0

_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020

_SW_MAXIMIZE = 3
_SW_MINIMIZE = 6
_SW_SHOW = 5
_SW_RESTORE = 9

_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2

_SM_CXSIZEFRAME = 32
_SM_CYSIZEFRAME = 33
_SM_CXPADDEDBORDER = 92

#: 窗口边框宽度兜底值（读不到系统度量时用）。
_DEFAULT_PAD = 8


if IS_WIN:                                     # pragma: no cover - 只在 Windows 上定义
    from ctypes import wintypes as _wt

    _LONG_PTR = ctypes.c_ssize_t
    _WNDPROC = ctypes.WINFUNCTYPE(_LONG_PTR, _wt.HWND, _wt.UINT,
                                  _wt.WPARAM, _wt.LPARAM)

    class _MINMAXINFO(ctypes.Structure):
        _fields_ = [
            ("ptReserved", _wt.POINT),
            ("ptMaxSize", _wt.POINT),
            ("ptMaxPosition", _wt.POINT),
            ("ptMinTrackSize", _wt.POINT),
            ("ptMaxTrackSize", _wt.POINT),
        ]

    class _WINDOWPOS(ctypes.Structure):
        _fields_ = [
            ("hwnd", _wt.HWND),
            ("hwndInsertAfter", _wt.HWND),
            ("x", ctypes.c_int),
            ("y", ctypes.c_int),
            ("cx", ctypes.c_int),
            ("cy", ctypes.c_int),
            ("flags", _wt.UINT),
        ]

    class _NCCALCSIZE_PARAMS(ctypes.Structure):
        _fields_ = [("rgrc", _wt.RECT * 3), ("lppos", ctypes.POINTER(_WINDOWPOS))]


_api_cache = None


def _api():
    """取 user32 并一次性声明签名。

    不声明 argtypes/restype 的后果实测过：`GetWindowLongPtrW` 默认按 `int` 返回，
    64 位窗口过程指针被截成低 32 位，`CallWindowProcW` 立刻访问违规。
    """
    global _api_cache
    if _api_cache is not None:
        return _api_cache or None
    if not IS_WIN:
        return None
    try:                                        # pragma: no cover - Windows only
        u = ctypes.windll.user32
        u.GetParent.restype = ctypes.c_void_p
        u.GetParent.argtypes = [ctypes.c_void_p]
        u.GetWindowLongPtrW.restype = ctypes.c_void_p
        u.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        u.SetWindowLongPtrW.restype = ctypes.c_void_p
        u.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                        ctypes.c_void_p]
        u.CallWindowProcW.restype = _LONG_PTR
        u.CallWindowProcW.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
            ctypes.c_size_t, ctypes.c_ssize_t,
        ]
        u.GetWindowLongW.restype = ctypes.c_long
        u.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        u.SetWindowLongW.restype = ctypes.c_long
        u.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
        u.SetWindowPos.restype = ctypes.c_int
        u.SetWindowPos.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        ]
        u.ShowWindow.restype = ctypes.c_int
        u.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        u.IsZoomed.restype = ctypes.c_int
        u.IsZoomed.argtypes = [ctypes.c_void_p]
        u.IsIconic.restype = ctypes.c_int
        u.IsIconic.argtypes = [ctypes.c_void_p]
        u.IsWindowVisible.restype = ctypes.c_int
        u.IsWindowVisible.argtypes = [ctypes.c_void_p]
        u.SetForegroundWindow.restype = ctypes.c_int
        u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        u.BringWindowToTop.restype = ctypes.c_int
        u.BringWindowToTop.argtypes = [ctypes.c_void_p]
        u.GetWindowRect.restype = ctypes.c_int
        u.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_wt.RECT)]
        u.GetClientRect.restype = ctypes.c_int
        u.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_wt.RECT)]
        u.AdjustWindowRectEx.restype = ctypes.c_int
        u.AdjustWindowRectEx.argtypes = [
            ctypes.POINTER(_wt.RECT), ctypes.c_uint, ctypes.c_int, ctypes.c_uint,
        ]
        u.GetSystemMetrics.restype = ctypes.c_int
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        _api_cache = u
        return u
    except Exception as exc:                    # noqa: BLE001
        log.warning("加载 user32 失败，退回普通窗口：%s", exc)
        _api_cache = False
        return None


def _frame_delta(hwnd: int) -> tuple[int, int, int, int]:
    """客户区到窗口矩形的扩张量 (left, top, right, bottom)。

    `top` 含标题栏高度，所以普通态把它整个加回去就等于"客户区 = 窗口矩形"。
    """
    u = _api()
    if u is None or not hwnd:
        return (0, 0, 0, 0)
    try:                                        # pragma: no cover - Windows only
        style = u.GetWindowLongW(hwnd, -16) & 0xFFFFFFFF
        ex = u.GetWindowLongW(hwnd, _GWL_EXSTYLE) & 0xFFFFFFFF
        r = _wt.RECT(0, 0, 0, 0)
        if not u.AdjustWindowRectEx(ctypes.byref(r), style, 0, ex):
            return (0, 0, 0, 0)
        return (-r.left, -r.top, r.right, r.bottom)
    except Exception:                           # noqa: BLE001
        return (0, 0, 0, 0)


def _border_pad() -> tuple[int, int]:
    """最大化时系统给窗口外扩的边框厚度 (x, y)。"""
    u = _api()
    if u is None:
        return (_DEFAULT_PAD, _DEFAULT_PAD)
    try:                                        # pragma: no cover - Windows only
        pad = u.GetSystemMetrics(_SM_CXPADDEDBORDER)
        return (u.GetSystemMetrics(_SM_CXSIZEFRAME) + pad,
                u.GetSystemMetrics(_SM_CYSIZEFRAME) + pad)
    except Exception:                           # noqa: BLE001
        return (_DEFAULT_PAD, _DEFAULT_PAD)


class Win32Window:
    """Tk 顶层窗口的 Win32 宿主（无边框、系统最小化/最大化、原生拖动与缩放）。

    非 Windows 上整类退化为空实现，调用一律无副作用，调用方不必分平台。
    """

    def __init__(self, root: tk.Misc) -> None:
        self.root = root
        self._hwnd = 0
        self._proc = None                  # 必须留引用，否则回调会被 GC 掉
        self._old_proc = None
        self._frame = (0, 0, 0, 0)
        self._pad = (_DEFAULT_PAD, _DEFAULT_PAD)
        self._min_size = (0, 0)
        self._track_min = (0, 0)
        self._restore_size = (0, 0)
        self.available = bool(IS_WIN and _api())
        #: 窗口失去激活时的回调（App 用它收掉展开的下拉列表）。
        #:
        #: **硬性约束：这个回调里绝对不能调用 tkinter**（包括 after_idle）。
        #: 它是在窗口过程里同步跑的，而窗口过程由 Tcl 的事件分发调入 —— 那一段
        #: `_tkinter` 已经把 GIL 放掉了，此时再从回调里调回 Tcl 会让 CPython 抛
        #: `Fatal Python error: PyEval_RestoreThread ... the GIL is released`，
        #: 进程当场消失（实测：对话框开着切窗口必崩）。
        #: 所以这里的实现只能设一个标志位，真正的 Tk 操作留给 _tick 去做。
        self.on_deactivate = None

    # ---------- 生命周期 ----------
    def handle(self) -> int:
        """真正的顶层 wrapper HWND（`winfo_id` 是 Tk 的内部子窗口）。"""
        if not self.available:
            return 0
        try:
            wid = int(self.root.winfo_id())
        except Exception:                       # noqa: BLE001
            return 0
        u = _api()
        if u is None:
            return wid
        return int(u.GetParent(wid) or 0) or wid

    def attach(self, min_size: tuple[int, int] | None = None) -> bool:
        """挂上无边框处理。窗口首次显示前调用才不会闪。"""
        if not self.available:
            return False
        root = self.root
        try:
            if not root.winfo_exists():
                return False
        except Exception:                       # noqa: BLE001
            return False
        hidden = False
        try:
            hidden = not root.winfo_ismapped()
            if hidden:
                root.withdraw()                 # 改样式期间别让人看见
        except Exception:                       # noqa: BLE001
            hidden = False
        try:
            root.update_idletasks()
        except Exception:                       # noqa: BLE001
            pass
        hwnd = self.handle()
        if not hwnd:
            return False
        try:                                    # pragma: no cover - Windows only
            u = _api()
            self._hwnd = hwnd
            self._frame = _frame_delta(hwnd)
            self._pad = _border_pad()
            if min_size:
                self.set_min_size(*min_size)
            r = _wt.RECT()
            if u.GetWindowRect(hwnd, ctypes.byref(r)):
                self._restore_size = (r.right - r.left, r.bottom - r.top)
            if self._proc is None:
                self._proc = _WNDPROC(self._wndproc)
                self._old_proc = u.SetWindowLongPtrW(
                    hwnd, _GWLP_WNDPROC,
                    ctypes.cast(self._proc, ctypes.c_void_p))
                if not self._old_proc:
                    log.warning("子类化顶层窗口失败，退回普通窗口")
                    self._proc = None
                    self.available = False
                    return False
            ex = u.GetWindowLongW(hwnd, _GWL_EXSTYLE) & 0xFFFFFFFF
            u.SetWindowLongW(hwnd, _GWL_EXSTYLE,
                             (ex | _WS_EX_APPWINDOW) & ~_WS_EX_TOOLWINDOW)
            u.SetWindowPos(hwnd, None, 0, 0, 0, 0,
                           _SWP_FRAMECHANGED | _SWP_NOMOVE | _SWP_NOSIZE
                           | _SWP_NOZORDER | _SWP_NOACTIVATE)
            log.info("无边框窗口就绪（边框 %s，最小 %s）",
                     self._frame, self._min_size)
            return True
        except Exception as exc:                # noqa: BLE001
            log.warning("无边框窗口初始化失败：%s", exc)
            return False
        finally:
            if hidden:
                try:
                    root.deiconify()
                except Exception:               # noqa: BLE001
                    pass

    def detach(self) -> None:
        """恢复原始窗口过程（退出前调用，别让回调在解释器收尾时被调）。"""
        u = _api()
        if u is None or not self._hwnd or not self._old_proc:
            self._proc = None
            return
        try:                                    # pragma: no cover - Windows only
            u.SetWindowLongPtrW(self._hwnd, _GWLP_WNDPROC,
                                ctypes.c_void_p(self._old_proc))
        except Exception:                       # noqa: BLE001
            pass
        self._old_proc = None
        self._proc = None

    def set_min_size(self, width: int, height: int) -> None:
        """最小尺寸（客户区语义，和 `wm minsize` 一致）。

        系统在 `WM_GETMINMAXINFO` 里比较的是**窗口矩形**，所以这里先把边框补上：
        两边口径不一致时，把窗口拖到最小会看到它被 Tk 顶回去一下。
        """
        self._min_size = (int(width), int(height))
        left, top, right, bottom = self._frame
        self._track_min = (int(width) + left + right, int(height) + top + bottom)

    def track_min_size(self) -> tuple[int, int]:
        """窗口矩形的最小值（拖动缩放时的下限用这个）。"""
        if self._track_min[0] > 0 and self._track_min[1] > 0:
            return self._track_min
        return self._min_size

    # ---------- 窗口过程 ----------
    def _wndproc(self, hwnd, msg, wparam, lparam):   # pragma: no cover - 系统回调
        try:
            if msg == _WM_NCCALCSIZE and wparam:
                ret = self._call_old(hwnd, msg, wparam, lparam)
                params = ctypes.cast(
                    lparam, ctypes.POINTER(_NCCALCSIZE_PARAMS)).contents
                left, top, right, bottom = self._frame
                padx, pady = self._pad
                rc = params.rgrc[0]
                if self._is_zoomed_handle(hwnd):
                    # 系统已按"最大化窗口矩形"算过一遍，只需把多算的标题栏退掉
                    rc.left += left - padx
                    rc.top -= top - pady
                    rc.right -= right - padx
                    rc.bottom -= bottom - pady
                else:
                    rc.left -= left
                    rc.top -= top
                    rc.right += right
                    rc.bottom += bottom
                return ret
            if (msg == _WM_ACTIVATE
                    and (int(wparam) & 0xFFFF) == _WA_INACTIVE
                    and callable(self.on_deactivate)):
                try:
                    self.on_deactivate()
                except Exception:  # noqa: BLE001
                    pass
            if msg == _WM_GETMINMAXINFO:
                info = ctypes.cast(lparam, ctypes.POINTER(_MINMAXINFO)).contents
                tw, th = self.track_min_size()
                if tw > 0 and th > 0:
                    info.ptMinTrackSize.x = tw
                    info.ptMinTrackSize.y = th
                return 0
        except Exception:                       # noqa: BLE001
            pass
        return self._call_old(hwnd, msg, wparam, lparam)

    def _call_old(self, hwnd, msg, wparam, lparam):
        u = _api()
        if u is None or not self._old_proc:
            return 0
        return u.CallWindowProcW(self._old_proc, hwnd, msg, wparam, lparam)

    # ---------- 状态 ----------
    def _is_zoomed_handle(self, hwnd) -> bool:
        u = _api()
        return bool(u and hwnd and u.IsZoomed(hwnd))

    def is_zoomed(self) -> bool:
        return self._is_zoomed_handle(self.handle() or self._hwnd)

    def is_iconic(self) -> bool:
        u = _api()
        hwnd = self.handle() or self._hwnd
        return bool(u and hwnd and u.IsIconic(hwnd))

    def rect(self) -> tuple[int, int, int, int]:
        """窗口矩形 (x, y, w, h)。无边框后它同时就是客户区。"""
        u = _api()
        hwnd = self.handle() or self._hwnd
        if u is None or not hwnd:
            return (0, 0, 0, 0)
        r = _wt.RECT()
        if not u.GetWindowRect(hwnd, ctypes.byref(r)):
            return (0, 0, 0, 0)
        return (r.left, r.top, r.right - r.left, r.bottom - r.top)

    def remember_size(self) -> None:
        """记下最近一次"非最大化"的尺寸，拖出最大化时按它还原。"""
        if self.is_zoomed():
            return
        _x, _y, w, h = self.rect()
        if w > 1 and h > 1:
            self._restore_size = (w, h)

    # ---------- 动作 ----------
    def minimize(self) -> None:
        """最小化。窗口身份不变，任务栏按钮原地不动。

        `wm iconify` 是 Tk 侧的记录（它维护自己的 state 字段），ShowWindow 是
        系统侧的真实状态。两边都要走：只发前者的话，某些窗口样式下系统压根没
        最小化；只发后者的话 Tk 以为窗口还开着，之后 deiconify 就成了空操作
        —— 正是「最小化后托盘叫不回来」那个 bug。
        """
        u = _api()
        hwnd = self.handle()
        try:
            self.root.iconify()
        except Exception:                       # noqa: BLE001
            pass
        if u and hwnd and not u.IsIconic(hwnd):
            u.ShowWindow(hwnd, _SW_MINIMIZE)

    def show(self) -> None:
        """把窗口叫回前台：最小化 / 已隐藏 / 只是被别的窗口盖住，都适用。

        `SetForegroundWindow` 对「当前不是前台进程」的调用会被系统忽略，所以先
        做一次 topmost ↔ notopmost 的来回 —— 这一步只改 Z 序、不抢焦点，
        任何进程都做得成，做完窗口一定在最前面。
        """
        u = _api()
        hwnd = self.handle() or self._hwnd
        if u is None or not hwnd:
            return
        try:                                    # pragma: no cover - Windows only
            if u.IsIconic(hwnd):
                u.ShowWindow(hwnd, _SW_RESTORE)
            elif not u.IsWindowVisible(hwnd):
                u.ShowWindow(hwnd, _SW_SHOW)
            flags = _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE
            u.SetWindowPos(hwnd, _HWND_TOPMOST, 0, 0, 0, 0, flags)
            u.SetWindowPos(hwnd, _HWND_NOTOPMOST, 0, 0, 0, 0, flags)
            u.SetForegroundWindow(hwnd)
            u.BringWindowToTop(hwnd)
        except Exception as exc:                # noqa: BLE001
            log.info("还原窗口失败：%s", exc)

    def maximize(self) -> None:
        u = _api()
        hwnd = self.handle()
        if u and hwnd:
            self.remember_size()
            u.ShowWindow(hwnd, _SW_MAXIMIZE)

    def restore(self) -> None:
        u = _api()
        hwnd = self.handle()
        if u and hwnd:
            u.ShowWindow(hwnd, _SW_RESTORE)

    def toggle_maximize(self) -> None:
        if self.is_zoomed():
            self.restore()
        else:
            self.maximize()

    def move(self, x: int, y: int) -> None:
        u = _api()
        hwnd = self.handle()
        if u and hwnd:
            u.SetWindowPos(hwnd, None, int(x), int(y), 0, 0,
                           _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE)

    def set_bounds(self, x: int, y: int, width: int, height: int) -> None:
        """一次调用同时改位置与尺寸：缩边时只重排一轮，不出现两段跳。"""
        u = _api()
        hwnd = self.handle()
        if u and hwnd:
            u.SetWindowPos(hwnd, None, int(x), int(y),
                           max(1, int(width)), max(1, int(height)),
                           _SWP_NOZORDER | _SWP_NOACTIVATE)

    def restore_for_drag(self, mouse_x: float, mouse_y: float) -> tuple[int, int]:
        """最大化状态下被拖动：按鼠标横向比例还原，返回标题栏该去的位置。"""
        if not self.is_zoomed():
            return (0, 0)
        x, _y, w, _h = self.rect()
        ratio = min(1.0, max(0.0, (mouse_x - x) / max(1, w)))
        self.restore()
        width, _height = self._restore_size or (w, 0)
        return (int(mouse_x - width * ratio), int(mouse_y - 20))
