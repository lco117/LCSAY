"""系统托盘图标（Win32 Shell_NotifyIcon）。

为什么不用 pystray：它会连带拖进 Pillow（几十 MB），而这里只需要三件事 ——
一个图标、左键把窗口叫出来、右键弹一个菜单。Shell_NotifyIconW 自带，零新依赖。

线程模型：托盘必须有**自己的消息循环**（GetMessage），所以跑在一条后台线程里。
那条线程只做一件事：把鼠标动作翻译成 `on_event("show" | "menu")`，绝不碰任何
tkinter 对象 —— App 把事件塞进自己的 events 队列，由主线程的 _tick 处理。

单元名字的选择：窗口用从不 ShowWindow 的 WS_POPUP 隐藏窗口（不能用
HWND_MESSAGE —— 消息专用窗口不能当前台窗口，原生菜单就关不掉），不会出现在
任务栏和 Alt+Tab 里；图标挂在它下面，程序退出时 HICON 一定要 DestroyIcon，否则任务栏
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

# 右键菜单用 Win32 原生菜单（CreatePopupMenu + TrackPopupMenuEx）：
# 以前用 tk.Menu + tk_popup，那是 Tk 自己的弹出窗口 + 全局 grab —— 在无边框主窗口
# 上点「退出」经常什么都不发生（命令跑在菜单的嵌套事件循环里），而且切窗口后 grab
# 可能留在看不见的菜单上。原生菜单在自己的消息线程里跑，选完直接把动作丢回队列。
MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
MF_GRAYED = 0x00000001
TPM_RETURNCMD = 0x0100
TPM_RIGHTBUTTON = 0x0002
TPM_LEFTALIGN = 0x0000
WM_NULL = 0x0000
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x00000001, 0x00000002, 0x00000004

HWND_MESSAGE = -3
WS_POPUP = 0x80000000
WS_EX_TOOLWINDOW = 0x00000080
_SW_SHOWNOACTIVATE = 4
#: 离屏坐标：窗口必须「可见」才能成为前台窗口（原生菜单的前置条件），
#: 于是把它摆到屏幕外，1×1 像素、不进任务栏、不进 Alt+Tab。
_OFFSCREEN = -32000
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
    user32.CreatePopupMenu.restype = wintypes.HANDLE
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.AppendMenuW.argtypes = [wintypes.HANDLE, wintypes.UINT,
                                   ctypes.c_size_t, wintypes.LPCWSTR]
    user32.TrackPopupMenuEx.restype = wintypes.UINT
    user32.TrackPopupMenuEx.argtypes = [wintypes.HANDLE, wintypes.UINT,
                                        ctypes.c_int, ctypes.c_int,
                                        wintypes.HWND, ctypes.c_void_p]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [wintypes.HANDLE]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                    wintypes.WPARAM, wintypes.LPARAM]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                ctypes.POINTER(wintypes.DWORD)]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    return user32, kernel32, shell32


class TrayIcon:
    """一个托盘图标 + 左键/右键回调。

    on_event 在**托盘线程**里被调用，实现方必须自己保证线程安全
    （LCSAY 的做法是往 queue 里丢一条事件）。
    """

    def __init__(self, title: str, icon_path: str = "", on_event=None,
                 menu_provider=None) -> None:
        self.title = (title or "LCSAY")[:120]
        self.icon_path = icon_path or ""
        self.on_event = on_event
        #: 右键菜单内容由调用方给：返回 [("show", "显示窗口"), None, ("quit", "退出")]
        #: None 表示分隔线。**在托盘线程里调用**，只读快照，别在里面动 tkinter。
        self.menu_provider = menu_provider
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
            except Exception:  # noqa: BLE001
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
        except Exception as exc:            # 被安全软件拦、没有资源管理器……都会走到这里  # noqa: BLE001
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
        except Exception as exc:  # noqa: BLE001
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
        # 不用 HWND_MESSAGE：消息专用窗口**不能**成为前台窗口，而
        # TrackPopupMenuEx 要求先 SetForegroundWindow 才能在点菜单外面时正常关掉。
        # 换成从不 ShowWindow 的 WS_POPUP 隐藏窗口 —— 不会出现在任务栏和 Alt+Tab 里。
        hwnd = self._user32.CreateWindowExW(
            WS_EX_TOOLWINDOW, self._class_name, self.title, WS_POPUP,
            _OFFSCREEN, _OFFSCREEN, 1, 1, None, None, hinst, None)
        if not hwnd:
            raise OSError(f"CreateWindowExW 失败：{ctypes.get_last_error()}")
        self._hwnd = hwnd
        # 「可见」但 1×1 且在屏幕外：SetForegroundWindow / TrackPopupMenuEx 都要求
        # 窗口可见，而 HWND_MESSAGE 那种消息专用窗口永远做不到这一点。
        self._user32.ShowWindow(hwnd, _SW_SHOWNOACTIVATE)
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
            except Exception:  # noqa: BLE001
                pass
            self._nid = None
        if self._hicon:
            try:
                self._user32.DestroyIcon(self._hicon)
            except Exception:  # noqa: BLE001
                pass
            self._hicon = None

    def _force_foreground(self, hwnd):
        """抢前台，返回原来的前台窗口（菜单关掉后要还回去）。"""
        user32 = self._user32
        previous = None
        try:
            foreground = user32.GetForegroundWindow()
            previous = int(foreground) if foreground else None
            target_tid = wintypes.DWORD()
            if foreground:
                user32.GetWindowThreadProcessId(foreground, ctypes.byref(target_tid))
            current = self._kernel32.GetCurrentThreadId()
            attached = bool(target_tid.value) and target_tid.value != current
            if attached:
                user32.AttachThreadInput(current, target_tid.value, True)
            user32.SetForegroundWindow(hwnd)
            user32.BringWindowToTop(hwnd)
            if attached:
                user32.AttachThreadInput(current, target_tid.value, False)
        except Exception as exc:                # noqa: BLE001
            log.info("抢前台失败（菜单可能一闪而过）：%s", exc)
        return previous

    def _restore_foreground(self, previous) -> None:
        """菜单关掉之后把前台还给原来的窗口。

        不还的话，前台会停在我们那个屏幕外的 1×1 窗口上 —— 用户右键看完菜单，
        游戏 / 编辑器就丢了焦点，很容易被当成「程序把别的窗口抢走了」。
        """
        if not previous:
            return
        try:
            self._user32.SetForegroundWindow(wintypes.HWND(previous))
        except Exception:                       # noqa: BLE001
            pass

    def _menu_items(self) -> list:
        provider = self.menu_provider
        if callable(provider):
            try:
                items = provider()
            except Exception as exc:            # noqa: BLE001
                log.info("托盘菜单内容取不到：%s", exc)
                items = None
            if items:
                return items
        return [("show", "Show window"), None, ("quit", "Quit")]

    def _popup_menu(self) -> None:
        """在托盘线程里弹 Win32 原生菜单，选完把动作丢回主线程。"""
        user32 = self._user32
        hwnd = self._hwnd
        if not hwnd:
            return
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        actions: dict[int, str] = {}
        try:
            index = 0
            for item in self._menu_items():
                if item is None:
                    user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                    continue
                action, label = item[0], item[1]
                index += 1
                user32.AppendMenuW(menu, MF_STRING, index, str(label))
                actions[index] = action
            point = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(point))
            # 弹菜单前必须把自己设成前台窗口，否则菜单会立刻被系统关掉（选不中）。
            # 直接 SetForegroundWindow 在「不是前台进程」时会被忽略，所以先临时
            # 挂到当前前台线程的输入队列上 —— 这是让非前台进程抢焦点的标准手法。
            previous = self._force_foreground(hwnd)
            log.info("托盘菜单：%d 项，位置 (%d,%d)", len(actions), point.x, point.y)
            chosen = user32.TrackPopupMenuEx(
                menu, TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_LEFTALIGN,
                point.x, point.y, hwnd, None)
            log.info("托盘菜单返回 %s（Win32 错误 %s）", chosen, ctypes.get_last_error())
            user32.PostMessageW(hwnd, WM_NULL, 0, 0)
            self._restore_foreground(previous)
            action = actions.get(int(chosen or 0))
            if action:
                self._emit(action)
        except Exception as exc:                # noqa: BLE001
            log.info("托盘菜单失败：%s", exc)
        finally:
            try:
                user32.DestroyMenu(menu)
            except Exception:                   # noqa: BLE001
                pass

    def _emit(self, action: str) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(action)
        except Exception as exc:  # noqa: BLE001
            log.info("托盘回调失败：%s", exc)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                code = int(lparam) & 0xFFFF
                if code in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self._emit("show")
                elif code in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._popup_menu()
                return 0
            if self._taskbar_created and msg == self._taskbar_created:
                # 资源管理器重启过：图标全没了，重新挂一次（顺便重建 HICON）
                try:
                    self._add_icon()
                except Exception:  # noqa: BLE001
                    pass
                return 0
            if msg == WM_CLOSE:
                self._del_icon()
                self._user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self._user32.PostQuitMessage(0)
                return 0
        except Exception as exc:  # noqa: BLE001
            log.info("托盘窗口过程异常：%s", exc)
        return self._user32.DefWindowProcW(hwnd, msg, wparam, lparam)
