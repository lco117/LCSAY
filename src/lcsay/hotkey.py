"""全局热键（Windows RegisterHotKey），无需第三方库或管理员权限。

界面经 `EngineBridge` 把回调投回主线程；这里只负责「按下时通知一声」。
注意：RegisterHotKey 绑定在调用它的线程的消息队列上，所以注册和收消息必须在
同一个线程里，不能注册完把句柄交给别的线程。

另外两件事也放在这个模块里，因为它们都是「热键」的一部分：

1. 写法：`ctrl+alt+t` 的解析、归一和显示（录制时的按键翻译在 `ui/hotkeys.py`）。
2. 谁占着：RegisterHotKey 失败只回一个 1409（ERROR_HOTKEY_ALREADY_REGISTERED），
   系统没有任何公开 API 能查是谁注册的。所以这里按两张表推断：
     - Windows 自己攥着的组合（Win+L 锁屏、Ctrl+Shift+Esc 任务管理器……）；
     - 常见软件抢下来的默认热键（微信 Alt+A、QQ Ctrl+Alt+A、Steam Shift+Tab……），
       且只有那个进程真的在跑才敢报它的名字。
   两张表都没命中就老实说「其它程序」—— 宁可含糊，也不冤枉一个没在跑的程序。
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from ctypes import wintypes
from typing import Any

from .i18n import tr

log = logging.getLogger("hotkey")

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

#: 注册失败的 Win32 错误码
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

_MOD_NAMES = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT,
              "shift": MOD_SHIFT, "win": MOD_WIN, "super": MOD_WIN}
_NAMED_KEYS = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09,
    "esc": 0x1B, "escape": 0x1B, "backspace": 0x08,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "insert": 0x2D, "delete": 0x2E,
    "prior": 0x21, "pageup": 0x21, "next": 0x22, "pagedown": 0x22,
    "print": 0x2C, "printscreen": 0x2C, "pause": 0x13,
    "capslock": 0x14, "numlock": 0x90, "scrolllock": 0x91, "apps": 0x5D,
    "`": 0xC0,
    # 鼠标侧键：RegisterHotKey 不管鼠标，监听器里另走一条轮询的路
    "mouse4": 0x05, "mouse5": 0x06,
} | {f"f{i}": 0x6F + i for i in range(1, 25)}

#: 只用于显示：这些键的写法仍是 0xXX（和已经存下来的配置一致）
_KEY_LABELS = {0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/", 0xC0: "`",
               0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'",
               **{0x60 + i: f"Num{i}" for i in range(10)},
               0x6A: "Num*", 0x6B: "Num+", 0x6D: "Num-", 0x6E: "Num.", 0x6F: "Num/"}

MOUSE_VKS = frozenset({0x05, 0x06})
#: 轮询按键状态的间隔（鼠标侧键、等松开）
POLL_S = 0.01
_MOD_VKS = ((MOD_CONTROL, (0x11,)), (MOD_SHIFT, (0x10,)), (MOD_ALT, (0x12,)),
            (MOD_WIN, (0x5B, 0x5C)))

class HotkeyError(RuntimeError):
    """注册失败。带上是哪个热键、被谁占着，界面可以直接拿去显示。"""

    def __init__(self, message: str, spec: str = "", owner: str = "",
                 code: int = 0) -> None:
        super().__init__(message)
        self.spec = spec
        self.owner = owner
        self.code = int(code or 0)


def parse_hotkey(spec: str) -> tuple[int, int]:
    """把 "shift+alt+t" 解析成 (修饰键位组合, 虚拟键码)。"""
    parts = [p.strip().lower() for p in spec.replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise HotkeyError("热键为空")
    mods = 0
    key_part = None
    for part in parts:
        if part in _MOD_NAMES:
            mods |= _MOD_NAMES[part]
        else:
            key_part = part
    if key_part is None:
        raise HotkeyError(tr("热键 {spec} 缺少主键", spec=spec))
    if len(key_part) == 1 and key_part.isalnum():
        vk = ord(key_part.upper())
    elif key_part in _NAMED_KEYS:
        vk = _NAMED_KEYS[key_part]
    elif key_part.startswith("0x"):
        vk = int(key_part, 16)
    else:
        raise HotkeyError(f"无法识别的按键：{key_part}")
    return mods, vk


def format_hotkey(spec: str) -> str:
    """规范显示成 Shift+Alt+T 的形式。

    顺序固定 Ctrl → Shift → Alt → Win：同一组修饰键只有**一种写法**。
    以前是 Ctrl → Alt → Shift，于是用户录出来的「Alt+Shift」和默认值里的
    「shift+alt」看着像两个不同的热键，其实是同一个。
    """
    try:
        mods, vk = parse_hotkey(spec)
    except HotkeyError:
        return spec
    names = []
    if mods & MOD_CONTROL:
        names.append("Ctrl")
    if mods & MOD_SHIFT:
        names.append("Shift")
    if mods & MOD_ALT:
        names.append("Alt")
    if mods & MOD_WIN:
        names.append("Win")
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        names.append(chr(vk))
    elif vk in _KEY_LABELS:
        names.append(_KEY_LABELS[vk])
    else:
        for name, code in _NAMED_KEYS.items():
            if code == vk and len(name) > 1:
                names.append(name.capitalize())
                break
        else:
            names.append(f"0x{vk:02X}")
    return "+".join(names)


def canonical(spec: str) -> str:
    """比较用的规范写法：小写，修饰键固定 Ctrl → Shift → Alt → Win 的顺序。

    `canonical("Alt+Shift+T") == canonical("shift+alt+t") == "shift+alt+t"` ——
    占用表就是按这个键查的，界面里显示的也是它。
    """
    mods: set[str] = set()
    key = ""
    for part in (spec or "").replace(" ", "").split("+"):
        token = part.strip().lower()
        if not token:
            continue
        if token in _MOD_NAMES:
            mods.add({"control": "ctrl", "super": "win"}.get(token, token))
        else:
            key = token
    order = [name for name in ("ctrl", "shift", "alt", "win") if name in mods]
    if key:
        order.append(key)
    return "+".join(order)


def bare_key_allowed(key: str) -> bool:
    """裸键只放 F1–F24 和鼠标侧键：不带修饰的字母会被全局抢走，平时打字就打不出来了。"""
    key = (key or "").lower()
    if key in ("mouse4", "mouse5"):
        return True
    return key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24


# ---------- 注册失败时：谁占着 ----------
#: Windows 自己保留的组合（这些一定注册不上，报「系统」最准）
_SYSTEM_HOTKEYS = frozenset({
    "win+l", "win+d", "win+e", "win+r", "win+i", "win+s", "win+a", "win+x",
    "win+p", "win+k", "win+v", "win+tab", "win+space", "win+m", "win+g",
    "win+z", "win+w", "win+c", "win+0xbe",
    "win+up", "win+down", "win+left", "win+right", "win+home",
    "win+shift+s", "win+shift+left", "win+shift+right", "win+shift+up",
    "win+shift+down", "win+print",
    "alt+tab", "alt+esc", "alt+f4", "ctrl+esc", "ctrl+shift+esc",
    "ctrl+alt+delete", "ctrl+shift", "ctrl+space",
})

#: 常见软件自己的默认全局热键：(进程名, {规范组合: 显示名})。
#: 只有进程确实在跑时才报它的名字 —— 这张表只是「谁最可能」，进程表才是证据。
_APP_HOTKEYS: tuple[tuple[tuple[str, ...], dict[str, str]], ...] = (
    (("wechat.exe", "weixin.exe"), {"alt+a": "微信"}),
    (("qq.exe", "qqnt.exe"), {"ctrl+alt+a": "QQ"}),
    (("dingtalk.exe",), {"ctrl+shift+a": "钉钉"}),
    (("steam.exe", "steamwebhelper.exe"), {"shift+tab": "Steam"}),
    (("nvspcaps64.exe", "nvcontainer.exe", "nvidia share.exe"),
     {"alt+z": "NVIDIA 游戏内覆盖"}),
    (("snipaste.exe",), {"f1": "Snipaste"}),
    (("snippingtool.exe", "screenclippinghost.exe"),
     {"win+shift+s": "Windows 截图工具"}),
    (("gamebar.exe", "gamebarpresencewriter.exe"), {"win+g": "Xbox Game Bar"}),
    (("bdcam.exe",), {"f12": "Bandicam"}),
    (("fraps.exe",), {"f9": "Fraps"}),
    (("sgtool.exe", "sogoucloud.exe", "qqpinyin.exe", "qqpinyinsafeguard.exe"),
     {"ctrl+shift": "输入法", "ctrl+space": "输入法"}),
)

TH32CS_SNAPPROCESS = 0x00000002
MAX_PATH = 260


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * MAX_PATH),
    ]


def running_processes() -> set[str]:
    """当前所有进程的可执行文件名（小写）。拿不到就返回空集，绝不抛。"""
    return set(process_table().values())


def process_table() -> dict[int, str]:
    """PID → 可执行文件名（小写）。拿不到就返回空表，绝不抛。"""
    if sys.platform == "linux":
        from .linux.process import process_table as table

        return table()
    found: dict[int, str] = {}
    kernel32 = None
    handle = None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        handle = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not handle or handle == wintypes.HANDLE(-1).value:
            return found
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(handle, ctypes.byref(entry))
        while ok:
            name = (entry.szExeFile or "").strip().lower()
            if name:
                found[int(entry.th32ProcessID)] = name
            ok = kernel32.Process32NextW(handle, ctypes.byref(entry))
    except Exception:                           # noqa: BLE001
        return found
    finally:
        try:
            if handle and kernel32 is not None:
                kernel32.CloseHandle(handle)
        except Exception:                       # noqa: BLE001
            pass
    return found


#: 只用来试探的注册 id，和真正注册用的都不重
_PROBE_ID = 0xBFFF


def is_free(spec: str) -> bool:
    """这组键现在有没有人占着：注册一下马上放掉。出了意外当作没空出来。"""
    mods, vk = parse_hotkey(spec)
    if vk in MOUSE_VKS:
        return True
    if sys.platform == "linux":
        from .linux import x11

        try:
            x11.KeyWatch(mods, vk).close()
            return True
        except OSError:
            return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        if not user32.RegisterHotKey(None, _PROBE_ID, mods | MOD_NOREPEAT, vk):
            return False
        user32.UnregisterHotKey(None, _PROBE_ID)
        return True
    except Exception:                           # noqa: BLE001
        return False


def another_lcsay(table: dict[int, str] | None = None) -> bool:
    """是不是还开着另一个 LCSAY（比如安装版和单文件版一起开）。

    单文件版自己就有两个进程，父进程不算。
    """
    mine = {os.getpid(), os.getppid()}
    found = process_table() if table is None else table
    return any(name.startswith("lcsay") for pid, name in found.items() if pid not in mine)


def owner_of(spec: str, processes: set[str] | None = None) -> str:
    """猜这个热键被谁占着（返回已翻译的显示名）。查不到就说「其它程序」。

    `processes` 是给测试注入的；正常调用自己去枚举进程表。
    """
    canon = canonical(spec)
    if canon in _SYSTEM_HOTKEYS:
        return tr("Windows 系统")
    running = running_processes() if processes is None else {p.lower() for p in processes}
    if running:
        for exes, table in _APP_HOTKEYS:
            label = table.get(canon)
            if label and any(exe in running for exe in exes):
                return tr(label)
    return tr("其它程序")


def occupied_message(spec: str, code: int = ERROR_HOTKEY_ALREADY_REGISTERED,
                     processes: set[str] | None = None) -> str:
    """失败文案：1409 只说「被 X 占用」，别的错误码带上码但仍给出猜测。"""
    hk = format_hotkey(spec)
    owner = owner_of(spec, processes)
    if int(code or 0) == ERROR_HOTKEY_ALREADY_REGISTERED:
        return tr("热键 {hk} 被 {owner} 占用，换一个组合再试。", hk=hk, owner=owner)
    return tr("热键 {hk} 注册失败（Win32 错误 {code}）：可能被 {owner} 占用。",
              hk=hk, code=int(code or 0), owner=owner)


class HotkeyListener(threading.Thread):
    """在独立线程里注册热键并等待消息。给了 `on_release` 的话，松开时也回调一次。

    鼠标侧键不能 RegisterHotKey：轮询按键状态，不装全局钩子，也不拦截这个键。
    """

    def __init__(self, spec: str, callback, hotkey_id: int = 0xB001,
                 daemon: bool = True, on_release=None) -> None:
        super().__init__(name="hotkey-listener", daemon=daemon)
        self.spec = spec
        self.mods, self.vk = parse_hotkey(spec)
        self.callback = callback
        self.on_release = on_release
        self._quit = threading.Event()
        self.hotkey_id = hotkey_id
        self._tid: int | None = None
        self._ready = threading.Event()
        self._error: str | None = None
        self._error_code = 0
        self._owner = ""
        self._watch: Any = None             # Linux 上用的 x11.KeyWatch
        if sys.platform == "win32":
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    def _run_x11(self) -> None:
        from .linux import x11

        try:
            self._watch = x11.KeyWatch(self.mods, self.vk)
        except OSError as exc:
            self._error = str(exc)
            if getattr(exc, "taken", False):
                self._error_code = ERROR_HOTKEY_ALREADY_REGISTERED
                self._owner = tr("其它程序")
                self._error = tr("热键 {hk} 被 {owner} 占用，换一个组合再试。",
                                 hk=format_hotkey(self.spec), owner=self._owner)
            self._ready.set()
            return
        self._ready.set()
        if self._quit.is_set():                 # 还没注册完就叫停了
            self._watch.stop()
        try:
            self._watch.run(lambda: self._call(self.callback),
                            lambda: self._call(self.on_release))
        except OSError as exc:
            log.warning("热键 %s 停了：%s", self.spec, exc)

    def _down(self, vk: int) -> bool:
        return bool(self._user32.GetAsyncKeyState(vk) & 0x8000)

    def _held_mods(self) -> int:
        return sum(flag for flag, keys in _MOD_VKS if any(self._down(vk) for vk in keys))

    def _call(self, callback) -> None:
        if callback is None:
            return
        try:
            callback()
        except Exception:  # noqa: BLE001
            pass

    def _wait_release(self) -> None:
        while self._down(self.vk) and not self._quit.wait(POLL_S):
            pass
        self._call(self.on_release)          # 监听停掉时也当作松开了

    def _poll_mouse(self) -> None:
        was = self._down(self.vk)            # 注册时就按着的不算
        while not self._quit.wait(POLL_S):
            down = self._down(self.vk)
            if down and not was and self._held_mods() == self.mods:
                self._call(self.callback)
                if self.on_release is not None:
                    self._wait_release()
                    down = False
            was = down

    def run(self) -> None:
        if sys.platform == "linux":
            self._run_x11()
            return
        if self.vk in MOUSE_VKS:
            self._ready.set()
            self._poll_mouse()
            return
        self._tid = self._kernel32.GetCurrentThreadId()
        # MOD_NOREPEAT：按住不放时只触发一次，避免连续开关
        if not self._user32.RegisterHotKey(None, self.hotkey_id,
                                           self.mods | MOD_NOREPEAT, self.vk):
            err = ctypes.get_last_error()
            self._error_code = int(err or 0)
            self._owner = owner_of(self.spec)
            self._error = occupied_message(self.spec, self._error_code)
            self._ready.set()
            return
        self._ready.set()

        msg = wintypes.MSG()
        while True:
            ret = self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret in (0, -1):
                break
            if msg.message == WM_HOTKEY and msg.wParam == self.hotkey_id:
                self._call(self.callback)
                if self.on_release is not None:
                    self._wait_release()
        self._user32.UnregisterHotKey(None, self.hotkey_id)

    def wait_ready(self, timeout: float = 3.0) -> None:
        self._ready.wait(timeout)
        if self._error:
            raise HotkeyError(self._error, spec=self.spec, owner=self._owner,
                              code=self._error_code)

    def stop(self, wait: float = 1.5) -> None:
        """让监听线程退出，并**等它真的注销完**。

        只投 WM_QUIT 就返回的话，线程还在 GetMessage 里，旧的 RegisterHotKey 仍然有效：
        换热键时新旧两个组合会同时触发，而且马上重注册同一个组合会被自己占着报 1409。
        """
        self._quit.set()
        if self._watch is not None:
            self._watch.stop()
        if self._tid:
            # PostThreadMessageW 是 user32 的导出，不是 kernel32 的 —— 写错了会抛
            # AttributeError，被调用处的 except 吞掉，热键就永远注销不掉：
            # 换热键之后新旧两个组合同时生效，重注册同一个组合还会报「已被占用」。
            self._user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
        try:
            if self.is_alive() and threading.current_thread() is not self:
                self.join(wait)
        except RuntimeError:
            pass
