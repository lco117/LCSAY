"""X11（含 XWayland）：全局热键、发按键、看前台窗口、取屏幕和窗口的画面。

直接调系统里的 libxcb，不用 Xlib：Xlib 遇到「这组键被占着」这类错误默认会结束整个程序，
要改就得换掉全程序共用的处理函数，会和 Qt 抢；xcb 是谁发的请求谁自己收错误。

在 Wayland 桌面上，只有焦点在 XWayland 窗口（VRChat 这类 Proton 游戏就是）里时这些才有效：
系统不让程序看到、也不让程序往原生 Wayland 窗口里发按键。
"""

from __future__ import annotations

import ctypes
import logging
import os
import select
import struct
import threading
from collections.abc import Callable, Collection, Iterator
from functools import cache
from typing import Any, TypeVar

from ..i18n import tr

log = logging.getLogger("linux.x11")

T = TypeVar("T")

SHIFT, LOCK, CONTROL, ALT, NUM_LOCK, SUPER = 1, 2, 4, 8, 16, 64
#: 我们管的修饰键；大写锁定、数字锁定开没开都算同一组键
MODIFIERS = SHIFT | CONTROL | ALT | SUPER
#: hotkey.py 里的修饰键位（Win32 的写法）→ X11 的
_WIN_MODS = ((0x0001, ALT), (0x0002, CONTROL), (0x0004, SHIFT), (0x0008, SUPER))
#: 鼠标侧键的虚拟键码 → X11 的按钮号
MOUSE_BUTTONS = {0x05: 8, 0x06: 9}

KEY_PRESS, KEY_RELEASE, MAPPING_NOTIFY, GENERIC = 2, 3, 34, 35
RAW_BUTTON_PRESS, RAW_BUTTON_RELEASE = 15, 16
ALL_MASTER_DEVICES = 1
BAD_ACCESS = 10
Z_PIXMAP, ALL_PLANES = 2, 0xFFFFFFFF
VIEWABLE = 2
#: 按住时多久看一次松开没有
HOLD_POLL_S = 0.01

#: Windows 虚拟键码 → X11 的 keysym
KEYSYMS: dict[int, int] = {
    **{code: code + 0x20 for code in range(0x41, 0x5B)},        # A–Z 用小写的 keysym
    **{code: code for code in range(0x30, 0x3A)},
    **{0x70 + i: 0xFFBE + i for i in range(24)},                # F1–F24
    **{0x60 + i: 0xFFB0 + i for i in range(10)},                # 小键盘数字
    0x6A: 0xFFAA, 0x6B: 0xFFAB, 0x6D: 0xFFAD, 0x6E: 0xFFAE, 0x6F: 0xFFAF,
    0x20: 0x20, 0x0D: 0xFF0D, 0x09: 0xFF09, 0x1B: 0xFF1B, 0x08: 0xFF08,
    0x26: 0xFF52, 0x28: 0xFF54, 0x25: 0xFF51, 0x27: 0xFF53,
    0x24: 0xFF50, 0x23: 0xFF57, 0x2D: 0xFF63, 0x2E: 0xFFFF, 0x21: 0xFF55, 0x22: 0xFF56,
    0x2C: 0xFF61, 0x13: 0xFF13, 0x14: 0xFFE5, 0x90: 0xFF7F, 0x91: 0xFF14, 0x5D: 0xFF67,
    0xBA: 0x3B, 0xBB: 0x3D, 0xBC: 0x2C, 0xBD: 0x2D, 0xBE: 0x2E, 0xBF: 0x2F, 0xC0: 0x60,
    0xDB: 0x5B, 0xDC: 0x5C, 0xDD: 0x5D, 0xDE: 0x27,
}
_VKS = {keysym: vk for vk, keysym in KEYSYMS.items()}
_CONTROL_L = 0xFFE3
#: 美式键盘上的位置（X11 键码）：俄语之类的布局里没有拉丁字母，按位置认
_PHYSICAL = {vk: first + i
             for first, row in ((10, "1234567890"), (24, "QWERTYUIOP"), (38, "ASDFGHJKL"),
                                (52, "ZXCVBNM"))
             for i, vk in enumerate(row.encode())} | {
    0xBD: 20, 0xBB: 21, 0xDB: 34, 0xDD: 35, 0xBA: 47, 0xDE: 48, 0xC0: 49, 0xDC: 51,
    0xBC: 59, 0xBE: 60, 0xBF: 61}
_PHYSICAL_VKS = {code: vk for vk, code in _PHYSICAL.items()}


class XError(OSError):
    """X11 上做不成。`taken`：这组键已经被别的程序占着。"""

    def __init__(self, message: str, taken: bool = False) -> None:
        super().__init__(message)
        self.taken = taken


# ---------------------------------------------------------------- 键盘布局

class Keymap:
    """键码 → 每一列的 keysym。第 0、1 列是第一种布局，2、3 列是第二种，再往后是 AltGr。"""

    def __init__(self, first: int, width: int, keysyms: tuple[int, ...]) -> None:
        self._rows = {first + i: keysyms[i * width:(i + 1) * width]
                      for i in range(len(keysyms) // width if width else 0)}

    def code_for(self, keysym: int) -> int:
        """打得出这个字的键；没有返回 0。"""
        for column in range(4):
            for code, row in self._rows.items():
                if column < len(row) and row[column] == keysym:
                    return code
        return 0

    def code_for_vk(self, vk: int) -> int:
        keysym = KEYSYMS.get(vk)
        return (self.code_for(keysym) if keysym else 0) or _PHYSICAL.get(vk, 0)

    def vk_for(self, code: int) -> int:
        """按下的键 → 虚拟键码。注册时找不回同一个键的不算（返回 0），免得录的和按的不是一个。"""
        found = [_VKS[keysym] for keysym in self._rows.get(code, ())[:4] if keysym in _VKS]
        if code in _PHYSICAL_VKS:
            found.append(_PHYSICAL_VKS[code])
        return next((vk for vk in found if self.code_for_vk(vk) == code), 0)


def x_modifiers(win_mods: int) -> int:
    return sum(ours for theirs, ours in _WIN_MODS if win_mods & theirs)


# ---------------------------------------------------------------- xcb

class _Cookie(ctypes.Structure):
    _fields_ = [("sequence", ctypes.c_uint)]


class _Screens(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("rem", ctypes.c_int), ("index", ctypes.c_int)]


_PTR, _U8, _U16, _U32 = ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint16, ctypes.c_uint32


@cache
def _library(name: str) -> Any:
    try:
        return ctypes.CDLL(name)
    except OSError as exc:
        raise XError(tr("缺少系统库 {name}，装上再试", name=name)) from exc


@cache
def _function(library: str, name: str, result: Any, *args: Any) -> Any:
    func = getattr(_library(library), name)
    func.restype, func.argtypes = result, list(args)
    return func


def _xcb(name: str, result: Any, *args: Any) -> Any:
    return _function("libxcb.so.1", f"xcb_{name}", result, *args)


def _free(pointer: int) -> None:
    _function("libc.so.6", "free", None, _PTR)(pointer)


class Display:
    """一条到 X 服务器的连接。"""

    def __init__(self) -> None:
        self._c = _xcb("connect", _PTR, ctypes.c_char_p, _PTR)(None, None)
        if self.broken:
            self.close()
            raise XError(tr("连不上 X11。Wayland 桌面要装着 XWayland"))
        setup = _xcb("get_setup", _PTR, _PTR)(self._c)
        self._first, self._last = ctypes.string_at(setup + 34, 2)
        screens = _xcb("setup_roots_iterator", _Screens, _PTR)(setup)
        self.root = _U32.from_address(screens.data).value
        self.fd = _xcb("get_file_descriptor", ctypes.c_int, _PTR)(self._c)
        self._atoms: dict[str, int] = {}

    @property
    def broken(self) -> bool:
        return not self._c or bool(_xcb("connection_has_error", ctypes.c_int, _PTR)(self._c))

    def close(self) -> None:
        connection, self._c = self._c, None
        if connection:
            _xcb("disconnect", None, _PTR)(connection)

    def flush(self) -> None:
        _xcb("flush", ctypes.c_int, _PTR)(self._c)

    def _ask(self, name: str, *args: tuple[Any, Any], library: str = "libxcb.so.1") -> bytes:
        """发一个有回答的请求，返回回答的原始字节。"""
        types, values = [kind for kind, _v in args], [value for _k, value in args]
        cookie = _function(library, f"xcb_{name}", _Cookie, _PTR, *types)(self._c, *values)
        reply = _function(library, f"xcb_{name}_reply", _PTR, _PTR, _Cookie, _PTR)(
            self._c, cookie, None)
        if not reply:
            raise XError(name)
        try:
            return ctypes.string_at(reply, 32 + 4 * _U32.from_address(reply + 4).value)
        finally:
            _free(reply)

    def _do(self, name: str, *args: tuple[Any, Any], library: str = "libxcb.so.1") -> int:
        """发一个没有回答的请求，等它做完。返回 X 的错误码，0 是成功。"""
        types, values = [kind for kind, _v in args], [value for _k, value in args]
        cookie = _function(library, f"xcb_{name}_checked", _Cookie, _PTR, *types)(
            self._c, *values)
        error = _xcb("request_check", _PTR, _PTR, _Cookie)(self._c, cookie)
        if not error:
            return 0
        try:
            return ctypes.string_at(error, 2)[1]
        finally:
            _free(error)

    def events(self) -> Iterator[bytes]:
        """已经到了的事件，每个取前 32 字节。"""
        poll = _xcb("poll_for_event", _PTR, _PTR)
        while event := poll(self._c):
            try:
                yield ctypes.string_at(event, 32)
            finally:
                _free(event)

    # -- 键盘 --
    def keymap(self) -> Keymap:
        count = self._last - self._first + 1
        reply = self._ask("get_keyboard_mapping", (_U8, self._first), (_U8, count))
        return Keymap(self._first, reply[1], struct.unpack(f"={(len(reply) - 32) // 4}I",
                                                           reply[32:]))

    def key_down(self, code: int) -> bool:
        return bool(self._ask("query_keymap")[8 + code // 8] & (1 << code % 8))

    def held(self) -> int:
        """现在按着哪些修饰键。"""
        reply = self._ask("query_pointer", (_U32, self.root))
        return struct.unpack_from("=H", reply, 24)[0] & MODIFIERS

    def grab(self, code: int, mods: int) -> None:
        for lock in (0, LOCK, NUM_LOCK, LOCK | NUM_LOCK):
            error = self._do("grab_key", (_U8, 0), (_U32, self.root), (_U16, mods | lock),
                             (_U8, code), (_U8, 1), (_U8, 1))
            if error:
                self.ungrab(code, mods)
                raise XError(f"X11 {error}", taken=error == BAD_ACCESS)

    def ungrab(self, code: int, mods: int) -> None:
        for lock in (0, LOCK, NUM_LOCK, LOCK | NUM_LOCK):
            self._do("ungrab_key", (_U8, code), (_U32, self.root), (_U16, mods | lock))

    def release_keyboard(self) -> None:
        """热键一触发，X 就把整个键盘都给了我们；马上还回去，不然按住说话时游戏收不到 WASD。"""
        self._do("ungrab_keyboard", (_U32, 0))

    def press(self, *codes: int) -> None:
        """依次按下，再倒着松开。"""
        steps = [(KEY_PRESS, code) for code in codes]
        steps += [(KEY_RELEASE, code) for code in reversed(codes)]
        for kind, code in steps:
            error = self._do("test_fake_input", (_U8, kind), (_U8, code), (_U32, 0),
                             (_U32, self.root), (ctypes.c_int16, 0), (ctypes.c_int16, 0),
                             (_U8, 0), library="libxcb-xtest.so.0")
            if error:
                raise XError(f"XTEST {error}")

    # -- 鼠标 --
    def watch_buttons(self) -> None:
        """从现在起收鼠标按键的通知。只是旁听，不拦：侧键在别的程序里照样有用。"""
        library = "libxcb-xinput.so.0"
        self._ask("input_xi_query_version", (_U16, 2), (_U16, 1), library=library)
        mask = struct.pack("=HHI", ALL_MASTER_DEVICES, 1,
                           1 << RAW_BUTTON_PRESS | 1 << RAW_BUTTON_RELEASE)
        error = self._do("input_xi_select_events", (_U32, self.root), (_U16, 1),
                         (ctypes.c_char_p, mask), library=library)
        if error:
            raise XError(f"XInput {error}")

    # -- 窗口 --
    def _atom(self, name: str) -> int:
        if name not in self._atoms:
            raw = name.encode()
            reply = self._ask("intern_atom", (_U8, 0), (_U16, len(raw)), (ctypes.c_char_p, raw))
            self._atoms[name] = struct.unpack_from("=I", reply, 8)[0]
        return self._atoms[name]

    def _number(self, window: int, name: str) -> int | None:
        """窗口上一个 32 位的属性；没有返回 None。"""
        reply = self._ask("get_property", (_U8, 0), (_U32, window), (_U32, self._atom(name)),
                          (_U32, 0), (_U32, 0), (_U32, 1))
        return struct.unpack_from("=I", reply, 32)[0] if reply[1] == 32 and len(reply) > 32 \
            else None

    def active_window(self) -> int:
        """正在打字的窗口。没有、或者是原生 Wayland 窗口时返回 0。"""
        window = self._number(self.root, "_NET_ACTIVE_WINDOW")
        if window is not None:
            return window
        focus = struct.unpack_from("=I", self._ask("get_input_focus"), 8)[0]
        return 0 if focus in (0, 1, self.root) else focus   # 1 = 跟着鼠标走，没有特定窗口

    def pid_of(self, window: int) -> int:
        return self._number(window, "_NET_WM_PID") or 0

    def _numbers(self, window: int, name: str) -> tuple[int, ...]:
        """窗口上一串 32 位的属性；没有就是空的。"""
        reply = self._ask("get_property", (_U8, 0), (_U32, window), (_U32, self._atom(name)),
                          (_U32, 0), (_U32, 0), (_U32, 4096))
        count = struct.unpack_from("=I", reply, 16)[0] if reply[1] == 32 else 0
        return struct.unpack_from(f"={count}I", reply, 32)

    def windows(self) -> tuple[int, ...]:
        """各个程序的主窗口。窗口管理器没列清单时自己找：根窗口下面两层（第一层可能只是边框）。"""
        found = self._numbers(self.root, "_NET_CLIENT_LIST")
        if found:
            return found
        top = self._children(self.root)
        return top + tuple(inner for window in top for inner in self._children(window))

    def _children(self, window: int) -> tuple[int, ...]:
        try:
            reply = self._ask("query_tree", (_U32, window))
        except XError:                          # 刚好关掉了
            return ()
        return struct.unpack_from(f"={struct.unpack_from('=H', reply, 16)[0]}I", reply, 32)

    def shown(self, window: int) -> bool:
        """开着、没有最小化。"""
        if self._ask("get_window_attributes", (_U32, window))[26] != VIEWABLE:
            return False
        return self._atom("_NET_WM_STATE_HIDDEN") not in self._numbers(window, "_NET_WM_STATE")

    def area(self, window: int) -> tuple[int, int, int, int]:
        """窗口在整个屏幕上的 (左, 上, 宽, 高)，像素。"""
        width, height = struct.unpack_from("=HH", self._ask("get_geometry", (_U32, window)), 16)
        left, top = struct.unpack_from("=hh", self._ask(
            "translate_coordinates", (_U32, window), (_U32, self.root),
            (ctypes.c_int16, 0), (ctypes.c_int16, 0)), 12)
        return left, top, width, height

    def pointer(self) -> tuple[int, int]:
        """鼠标在整个屏幕上的位置，像素。"""
        x, y = struct.unpack_from("=hh", self._ask("query_pointer", (_U32, self.root)), 16)
        return x, y

    def pixels(self, window: int, left: int, top: int, width: int, height: int) -> bytes:
        """窗口（或根窗口）上一块的画面：前 32 字节是回答的头，后面每个像素 4 字节（B G R X）。"""
        reply = self._ask("get_image", (_U8, Z_PIXMAP), (_U32, window), (ctypes.c_int16, left),
                          (ctypes.c_int16, top), (_U16, width), (_U16, height),
                          (_U32, ALL_PLANES))
        if reply[1] not in (24, 32) or len(reply) < 32 + width * height * 4:
            raise XError(f"get_image depth {reply[1]}")
        return reply

    def activate(self, window: int) -> None:
        """请窗口管理器切到这个窗口。来源写 2（用户操作），不然会被当成抢焦点拦下来。"""
        event = struct.pack("=BBHIIIIIII", 33, 32, 0, window, self._atom("_NET_ACTIVE_WINDOW"),
                            2, 0, 0, 0, 0)
        self._do("send_event", (_U8, 0), (_U32, self.root), (_U32, 0x180000),
                 (ctypes.c_char_p, event))


# ---------------------------------------------------------------- 热键

class KeyWatch:
    """盯一组热键。建好就生效；被占着、连不上时抛 `XError`。`run` 要在单独线程里跑。"""

    def __init__(self, win_mods: int, vk: int) -> None:
        self._mods, self._vk = x_modifiers(win_mods), vk
        self._button = MOUSE_BUTTONS.get(vk, 0)
        self._code = 0
        self._quit = threading.Event()
        self._closing = threading.Lock()
        self._display = Display()
        self._wake_r, self._wake_w = os.pipe()
        try:
            if self._button:
                self._display.watch_buttons()
            else:
                self._bind()
        except BaseException:
            self.close()
            raise

    def _bind(self) -> None:
        code = self._display.keymap().code_for_vk(self._vk)
        if code == self._code:
            return
        if self._code:
            self._display.ungrab(self._code, self._mods)
            self._code = 0
        if not code:
            raise XError(tr("当前键盘上没有这个键"))
        self._display.grab(code, self._mods)
        self._code = code

    def stop(self) -> None:
        """别的线程调：让 `run` 返回。"""
        self._quit.set()
        with self._closing:                     # 已经收掉的话，这个号码可能归别人用了
            if self._wake_w >= 0:
                os.write(self._wake_w, b"x")

    def close(self) -> None:
        self._display.close()                   # 断开连接，占着的键也就放掉了
        with self._closing:
            if self._wake_w >= 0:
                os.close(self._wake_r)
                os.close(self._wake_w)
                self._wake_r = self._wake_w = -1

    def run(self, on_press: Callable[[], None], on_release: Callable[[], None]) -> None:
        """按下、松开各通知一次，按住不放不重复。停掉时还按着，也算松开。"""
        try:
            while not self._quit.is_set():
                if self._display.broken:
                    raise XError(tr("和 X11 的连接断了"))
                pressed = False
                for event in self._display.events():
                    pressed = self._pressed(event) or pressed
                if pressed:
                    on_press()
                    try:
                        self._wait_release()
                    finally:
                        on_release()
                else:
                    select.select([self._display.fd, self._wake_r], [], [])
        finally:
            self.close()

    def _pressed(self, event: bytes) -> bool:
        kind = event[0] & 0x7F
        if kind == KEY_PRESS and event[1] == self._code:
            self._display.release_keyboard()
            return True
        if kind == MAPPING_NOTIFY and event[4] == 1 and not self._button:
            try:
                self._bind()                    # 换了键盘布局，键的位置可能变了
            except XError as exc:
                log.info("换了键盘布局，热键没跟上：%s", exc)
            return False
        return self._raw_button(event) == RAW_BUTTON_PRESS and self._display.held() == self._mods

    def _raw_button(self, event: bytes) -> int:
        if not self._button or event[0] & 0x7F != GENERIC:
            return 0
        kind, detail = struct.unpack_from("=H", event, 8)[0], \
            struct.unpack_from("=I", event, 16)[0]
        return kind if detail == self._button else 0

    def _wait_release(self) -> None:
        while not self._quit.is_set() and not self._display.broken:
            if self._button:
                if any([self._raw_button(event) for event in self._display.events()]):
                    return                      # 又来一次按下 = 上次的松开没收到
                select.select([self._display.fd, self._wake_r], [], [])
                continue
            for event in self._display.events():
                self._pressed(event)            # 按住时系统会重复按下，每次都要把键盘还回去
            if not self._display.key_down(self._code):
                return
            self._quit.wait(HOLD_POLL_S)


# ---------------------------------------------------------------- 一次性的查询，共用一条连接

_lock = threading.Lock()
_shared: Display | None = None


def _with_display(ask: Callable[[Display], T], default: T) -> T:
    global _shared
    with _lock:
        try:
            if _shared is None or _shared.broken:
                if _shared is not None:
                    _shared.close()
                    _shared = None
                _shared = Display()
            return ask(_shared)
        except (OSError, AttributeError) as exc:
            log.debug("X11：%s", exc)
            return default


def screen_area() -> tuple[int, int, int, int]:
    """整个屏幕（几块显示器合起来）的 (左, 上, 宽, 高)；没有 X11 时宽高是 0。"""
    return _with_display(lambda d: d.area(d.root), (0, 0, 0, 0))


def window_area(window: int) -> tuple[int, int, int, int] | None:
    return _with_display(lambda d: d.area(window), None)


def root_pixels(left: int, top: int, width: int, height: int) -> bytes | None:
    return _with_display(lambda d: d.pixels(d.root, left, top, width, height), None)


def largest_window(pids: Collection[int]) -> int | None:
    """这些进程的窗口里最大、看得见的那扇；小于 320×200 的不算。"""
    def ask(display: Display) -> int | None:
        found = []
        for window in display.windows():
            try:
                if display.pid_of(window) not in pids or not display.shown(window):
                    continue
                _left, _top, width, height = display.area(window)
            except XError:                      # 刚好关掉了
                continue
            if width >= 320 and height >= 200:
                found.append((width * height, window))
        return max(found)[1] if found else None

    return _with_display(ask, None)


def pointer() -> tuple[int, int] | None:
    return _with_display(Display.pointer, None)


def held_modifier() -> bool:
    return _with_display(lambda d: d.held() != 0, False)


def foreground_window() -> int:
    return _with_display(Display.active_window, 0)


def foreground_is_mine() -> bool:
    """前台是自己的窗口，或者是贴不进去的原生 Wayland 窗口：都先别贴，说完的句子留在剪贴板里。"""
    def ask(display: Display) -> bool:
        window = display.active_window()
        return not window or display.pid_of(window) == os.getpid()

    return _with_display(ask, True)


def activate(window: int) -> None:
    if window:
        _with_display(lambda d: d.activate(window), None)


def send_ctrl_v() -> bool:
    def ask(display: Display) -> bool:
        if not display.active_window():
            log.info("没粘贴：前台不是 X11 窗口，译文留在剪贴板里")
            return False
        keys = display.keymap()
        control, letter = keys.code_for(_CONTROL_L), keys.code_for_vk(ord("V"))
        if not control or not letter:
            return False
        display.press(control, letter)
        return True

    return _with_display(ask, False)


def vk_from_keycode(code: int) -> int:
    """录热键时按下的键（X11 键码）→ Windows 虚拟键码；认不出返回 0。"""
    return _with_display(lambda d: d.keymap().vk_for(code), _PHYSICAL_VKS.get(code, 0))
