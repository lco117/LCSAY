"""全局热键（Windows RegisterHotKey），无需第三方库或管理员权限。

GUI 版用 Tk 的 `after` 轮询投递回调进主线程；这里只负责「按下时通知一声」。
注意：RegisterHotKey 绑定在调用它的线程的消息队列上，所以注册和收消息必须在
同一个线程里，不能注册完把句柄交给别的线程。
"""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

_MOD_NAMES = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT,
              "shift": MOD_SHIFT, "win": MOD_WIN}
_NAMED_KEYS = {
    "space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "insert": 0x2D, "delete": 0x2E, "`": 0xC0,
} | {f"f{i}": 0x6F + i for i in range(1, 25)}


class HotkeyError(RuntimeError):
    pass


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
        raise HotkeyError(f"热键 {spec} 缺少主键")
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
    """规范显示成 Shift+Alt+T 的形式。"""
    try:
        mods, vk = parse_hotkey(spec)
    except HotkeyError:
        return spec
    names = []
    if mods & MOD_CONTROL:
        names.append("Ctrl")
    if mods & MOD_ALT:
        names.append("Alt")
    if mods & MOD_SHIFT:
        names.append("Shift")
    if mods & MOD_WIN:
        names.append("Win")
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        names.append(chr(vk))
    else:
        for name, code in _NAMED_KEYS.items():
            if code == vk and len(name) > 1:
                names.append(name.capitalize())
                break
        else:
            names.append(f"0x{vk:02X}")
    return "+".join(names)


class HotkeyListener(threading.Thread):
    """在独立线程里注册热键并等待消息。"""

    def __init__(self, spec: str, callback, hotkey_id: int = 0xB001, daemon: bool = True) -> None:
        super().__init__(name="hotkey-listener", daemon=daemon)
        self.spec = spec
        self.mods, self.vk = parse_hotkey(spec)
        self.callback = callback
        self.hotkey_id = hotkey_id
        self._tid: int | None = None
        self._ready = threading.Event()
        self._error: str | None = None
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    def run(self) -> None:
        self._tid = self._kernel32.GetCurrentThreadId()
        # MOD_NOREPEAT：按住不放时只触发一次，避免连续开关
        if not self._user32.RegisterHotKey(None, self.hotkey_id, self.mods | MOD_NOREPEAT, self.vk):
            err = ctypes.get_last_error()
            self._error = (f"注册热键 {format_hotkey(self.spec)} 失败（Win32 错误 {err}）："
                           "可能已被其它程序占用。")
            self._ready.set()
            return
        self._ready.set()

        msg = wintypes.MSG()
        while True:
            ret = self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret in (0, -1):
                break
            if msg.message == WM_HOTKEY and msg.wParam == self.hotkey_id:
                try:
                    self.callback()
                except Exception:
                    pass
        self._user32.UnregisterHotKey(None, self.hotkey_id)

    def wait_ready(self, timeout: float = 3.0) -> None:
        self._ready.wait(timeout)
        if self._error:
            raise HotkeyError(self._error)

    def stop(self) -> None:
        if self._tid:
            self._kernel32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
