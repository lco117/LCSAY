"""系统托盘图标（Win32 Shell_NotifyIcon）。

为什么不用 pystray：它会连带拖进 Pillow（几十 MB），而这里只需要三件事 ——
一个图标、左键把窗口叫出来、右键弹一个菜单。Shell_NotifyIconW 自带，零新依赖。

线程模型：托盘必须有**自己的消息循环**（GetMessage），所以跑在一条后台线程里。
那条线程只做一件事：把鼠标动作翻译成 `on_event("show" | "menu")`，绝不碰任何
tkinter 对象 —— App 把事件塞进自己的 events 队列，由主线程的 _tick 处理。

单元名字的选择：窗口用 HWND_MESSAGE（消息专用窗口），不会出现在任务栏和
Alt+Tab 里；图标挂在它下面，程序退出时 HICON 一定要 DestroyIcon，否则任务栏
里会留一个白板图标，直到资源管理器重启。
"""

from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes

log = logging.getLogger("tray")

WM_TRAY = 0x8000 + 1          # 自定义回调消息号
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x00000001, 0x00000002, 0x00000004

HWND_MESSAGE = -3
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
IDI_APPLICATION = 32512
ERROR_CLASS_ALREADY_EXISTS = 1410

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                            wintypes.WPARAM, wintypes.LPARAM)


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


def _win32():
    from ctypes import WinDLL

    user32 = WinDLL("user32", use_last_error=True)
    kernel32 = WinDLL("kernel32", use_last_error=True)
    shell32 = WinDLL("shell32", use_last_error=True)   # Shell_NotifyIconW 在这里
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.DefWindowProcW.restype = LRESULT
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                                  wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                  wintypes.UINT]
    user32.LoadIconW.restype = wintypes.HICON
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    shell32.Shell_NotifyIconW.argtypes = [
        wintypes.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
    user32.RegisterWindowMessageW.restype = wintypes.UINT
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    return user32, kernel32, shell32


class TrayIcon:
    """一个托盘图标 + 左键/右键回调。

    on_event 在**托盘线程**里被调用，实现方必须自己保证线程安全
    （LCSAY 的做法是往 queue 里丢一条事件）。
    """

    def __init__(self, title: str, icon_path: str = "", on_event=None) -> None:
        self.title = (title or "LCSAY")[:120]
        self.icon_path = icon_path or ""
        self.on_event = on_event
        self._user32, self._kernel32, self._shell32 = _win32()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._hwnd = None
        self._hicon = None
        self._nid = None
        self._taskbar_created = 0
        self._class_name = f"LCSAYTray{id(self):x}"
        # 必须一直挂着：回调函数被回收后窗口过程就指向野指针
        self._wndproc_ref = WNDPROC(self._wndproc)
        self._ok = False

    # ---------- 对外 ----------
    def start(self, timeout: float = 2.0) -> bool:
        if self._thread is not None:
            return self._ok
        self._thread = threading.Thread(target=self._run, name="tray", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return self._ok

    def stop(self) -> None:
        hwnd, self._hwnd = self._hwnd, None
        if hwnd:
            try:
                self._user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._ok = False

    @property
    def available(self) -> bool:
        return self._ok

    # ---------- 托盘线程 ----------
    def _run(self) -> None:
        try:
            self._create_window()
            self._add_icon()
        except Exception as exc:            # 被安全软件拦、没有资源管理器……都会走到这里
            log.info("托盘初始化失败：%s", exc)
            self._ready.set()
            return
        self._ok = True
        self._ready.set()
        msg = wintypes.MSG()
        try:
            while self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                self._user32.TranslateMessage(ctypes.byref(msg))
                self._user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            log.info("托盘消息循环退出：%s", exc)
        finally:
            self._ok = False

    def _create_window(self) -> None:
        hinst = self._kernel32.GetModuleHandleW(None)
        wc = _WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = self._class_name
        atom = self._user32.RegisterClassW(ctypes.byref(wc))
        if not atom and ctypes.get_last_error() != ERROR_CLASS_ALREADY_EXISTS:
            raise OSError(f"RegisterClassW 失败：{ctypes.get_last_error()}")
        hwnd = self._user32.CreateWindowExW(
            0, self._class_name, self.title, 0, 0, 0, 0, 0,
            wintypes.HWND(HWND_MESSAGE), None, hinst, None)
        if not hwnd:
            raise OSError(f"CreateWindowExW 失败：{ctypes.get_last_error()}")
        self._hwnd = hwnd
        # 资源管理器重启后所有托盘图标都会消失，系统会广播这条消息让我们重挂
        self._taskbar_created = self._user32.RegisterWindowMessageW(
            ctypes.c_wchar_p("TaskbarCreated"))

    def _load_icon(self):
        if self.icon_path:
            handle = self._user32.LoadImageW(
                None, ctypes.c_wchar_p(self.icon_path), IMAGE_ICON, 0, 0,
                LR_LOADFROMFILE | LR_DEFAULTSIZE)
            if handle:
                return handle
            log.info("托盘图标加载失败，改用系统默认图标：%s", self.icon_path)
        return self._user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION,
                                                       wintypes.LPCWSTR))

    def _add_icon(self) -> None:
        from .paths import exe_dir  # 仅用于日志定位，不参与图标选择

        if self._hicon is None:
            self._hicon = self._load_icon()
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._hicon
        nid.szTip = self.title
        self._nid = nid
        if not self._shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            raise OSError("Shell_NotifyIcon(NIM_ADD) 失败")
        log.info("托盘图标已挂上（图标：%s；程序目录：%s）",
                 self.icon_path or "系统默认", exe_dir())
    def _del_icon(self) -> None:
        if self._nid is not None:
            try:
                self._shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            except Exception:
                pass
            self._nid = None
        if self._hicon:
            try:
                self._user32.DestroyIcon(self._hicon)
            except Exception:
                pass
            self._hicon = None

    def _emit(self, action: str) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(action)
        except Exception as exc:
            log.info("托盘回调失败：%s", exc)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                code = int(lparam) & 0xFFFF
                if code in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self._emit("show")
                elif code in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._emit("menu")
                return 0
            if self._taskbar_created and msg == self._taskbar_created:
                # 资源管理器重启过：图标全没了，重新挂一次（顺便重建 HICON）
                try:
                    self._add_icon()
                except Exception:
                    pass
                return 0
            if msg == WM_CLOSE:
                self._del_icon()
                self._user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self._user32.PostQuitMessage(0)
                return 0
        except Exception as exc:
            log.info("托盘窗口过程异常：%s", exc)
        return self._user32.DefWindowProcW(hwnd, msg, wparam, lparam)
