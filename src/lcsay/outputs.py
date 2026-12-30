"""出口：VRChat chatbox（OSC）、系统剪贴板、历史记录。

三件事都做成「失败不抛」的：VRChat 没开、剪贴板被别的程序占着、磁盘满了，
都不该让翻译线程挂掉 —— 记一条日志，继续下一句。
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from dataclasses import dataclass

from .paths import history_path
from .secrets import harden

log = logging.getLogger("outputs")

CHATBOX_INPUT = "/chatbox/input"
CHATBOX_TYPING = "/chatbox/typing"
MAX_CHARS = 144
#: 两个气泡包之间至少隔这么久（流式识别刷新用；发得太密 VRChat 会吞掉）
LIVE_GAP_S = 1.0
#: 设置里能调到的最短间隔：再密 VRChat 会吞包
MIN_LIVE_GAP_S = 0.3


def live_text(partial: str, above: str = "", limit: int = MAX_CHARS,
              ellipsis: bool = True) -> str:
    """流式识别时的气泡内容：还没说完的原文带省略号；放得下就把上一条译文留在上面。

    原文太长只留末尾（正在说的那部分）。
    """
    tail = partial.strip() + ("…" if ellipsis else "")
    if len(tail) > limit:
        tail = "…" + tail[-(limit - 1):]
    if above and len(above) + 1 + len(tail) <= limit:
        return f"{above}\n{tail}"
    return tail


@dataclass
class OscConfig:
    host: str = "127.0.0.1"
    port: int = 9000


class ChatboxSender:
    """VRChat chatbox 的 OSC 输出。

    VRChat 侧设置：Action Menu → Options → OSC → Enabled。
    报文发往 127.0.0.1:9000，地址 /chatbox/input，参数为
      [文本, 立即发送(bool), 播放提示音(bool)]
    VRChat 的气泡没有提示音，第三个参数一律发 False；提示音由本机自己放（见 chime.py）。
    """

    def __init__(self, config: OscConfig | None = None) -> None:
        self.cfg = config or OscConfig()
        self._client = None
        self._last_send = 0.0
        self._last_live = 0.0          # 流式刷新单独记时：不占正式消息的停留时间
        self._live_text = ""           # 气泡上现在放的流式内容：一样的不重复发
        self.live_gap = LIVE_GAP_S     # 流式刷新的最短间隔（设置里可调）
        self._last_board = 0.0         # 气泡看板：同样不占
        self._lock = threading.Lock()

    def _ensure(self):
        if self._client is None:
            from pythonosc.udp_client import SimpleUDPClient

            self._client = SimpleUDPClient(self.cfg.host, self.cfg.port)
        return self._client

    def send(self, text: str) -> str:
        """发送一条消息。返回实际发出的文本（按 144 字符截断）。"""
        payload = (text or "").strip()
        if not payload:
            return ""
        if len(payload) > MAX_CHARS:
            payload = payload[:MAX_CHARS]
        with self._lock:
            try:
                self._ensure().send_message(
                    CHATBOX_INPUT,
                    [payload, True, False])
            except Exception as exc:  # noqa: BLE001
                log.warning("OSC 发送失败（VRChat 没开？）：%s", exc)
                return ""
            self._last_send = time.monotonic()
            self._live_text = ""
        return payload

    def clear(self) -> None:
        """把头顶那条气泡清掉（发一个空串）。"""
        with self._lock:
            try:
                self._ensure().send_message(CHATBOX_INPUT, ["", True, False])
            except Exception as exc:  # noqa: BLE001
                log.debug("清空气泡失败：%s", exc)
            self._last_send = time.monotonic()
            self._live_text = ""

    def refresh(self, text: str) -> str:
        """重发屏幕上那条（手动修正时用）：不带提示音。"""
        return self.send(text)

    def live(self, text: str) -> bool:
        """流式刷新气泡（不带提示音）。离上一个包太近就跳过这一次。"""
        with self._lock:
            now = time.monotonic()
            gap = max(MIN_LIVE_GAP_S, float(self.live_gap))
            if now - max(self._last_live, self._last_send, self._last_board) < gap:
                return False
            if text[:MAX_CHARS] == self._live_text:
                return False
            try:
                self._ensure().send_message(CHATBOX_INPUT, [text[:MAX_CHARS], True, False])
            except Exception as exc:  # noqa: BLE001
                log.debug("流式气泡发送失败：%s", exc)
                return False
            self._last_live = now
            self._live_text = text[:MAX_CHARS]
        return True

    def board(self, text: str) -> bool:
        """气泡看板（不带提示音）。刚发过别的就跳过这一次。"""
        with self._lock:
            now = time.monotonic()
            if now - max(self._last_live, self._last_send, self._last_board) < LIVE_GAP_S:
                return False
            try:
                self._ensure().send_message(CHATBOX_INPUT, [text[:MAX_CHARS], True, False])
            except Exception as exc:  # noqa: BLE001
                log.debug("看板发送失败：%s", exc)
                return False
            self._last_board = now
            self._live_text = ""
        return True

    def typing(self, active: bool = True) -> None:
        """显示/隐藏「正在输入」气泡。"""
        try:
            self._ensure().send_message(CHATBOX_TYPING, [bool(active)])
        except Exception:  # noqa: BLE001
            pass

    def wait_turn(self, min_interval: float) -> float:
        """按最小发送间隔节流，返回实际等待的秒数。

        VRChat 的 chatbox 没有公开速率限制，但实测低于约 1.5 秒发一条时，
        后发的会覆盖前一条而对方来不及读完，因此按消息长度动态取值。
        """
        with self._lock:
            now = time.monotonic()
            remain = min_interval - (now - self._last_send)
            recent = max(self._last_live, self._last_board)
            if recent:                             # 刚刷过流式内容或看板也要隔开
                remain = max(remain, min(min_interval, max(MIN_LIVE_GAP_S, self.live_gap))
                             - (now - recent))
        if remain > 0:
            time.sleep(remain)
            return remain
        return 0.0


#: 「写剪贴板 → 等一下 → Ctrl+V」中间不能让别的线程换掉剪贴板，否则贴出去的是另一句
CLIPBOARD = threading.RLock()
#: 界面上点「复制」时最多等粘贴这么久，不能把窗口卡住
COPY_WAIT_S = 0.4
#: 目标窗口收到 Ctrl+V 之后才去读剪贴板，给它这么久
PASTE_READ_S = 0.12
#: 该按 Ctrl+V 时手上正按着 Ctrl / Alt / Shift（比如按热键停止录音）：最多等这么久松开
RELEASE_WAIT_S = 1.0


def set_clipboard(text: str) -> bool:
    """写系统剪贴板（Win32，不依赖界面库 / pyperclip）。"""
    text = text or ""
    if not text:
        return False
    held = CLIPBOARD.acquire(timeout=COPY_WAIT_S)
    try:
        return _write_clipboard(text)
    finally:
        if held:
            CLIPBOARD.release()


def _write_clipboard(text: str) -> bool:
    if sys.platform == "linux":
        from .linux.desktop import set_clipboard as write

        return write(text)
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002

        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]

        if not user32.OpenClipboard(None):
            return False
        try:
            user32.EmptyClipboard()
            data = text.encode("utf-16-le") + b"\x00\x00"
            handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not handle:
                return False
            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                return False
            try:
                ctypes.memmove(pointer, data, len(data))
            finally:
                kernel32.GlobalUnlock(handle)
            user32.SetClipboardData(CF_UNICODETEXT, handle)
            return True
        finally:
            user32.CloseClipboard()
    except Exception as exc:  # noqa: BLE001
        log.info("写剪贴板失败：%s", exc)
        return False


def held_modifier() -> bool:
    """Ctrl / Alt / Shift / Win 有没有正按着：按着时发 Ctrl+V 会变成别的快捷键。"""
    if sys.platform == "linux":
        from .linux import x11

        return x11.held_modifier()
    try:
        import ctypes

        state = ctypes.WinDLL("user32", use_last_error=True).GetAsyncKeyState
        return any(state(vk) & 0x8000 for vk in (0x10, 0x11, 0x12, 0x5B, 0x5C))
    except Exception:  # noqa: BLE001
        return False


def wait_release(timeout: float) -> bool:
    """等 Ctrl / Alt / Shift / Win 都松开；到时间还按着返回 False。"""
    deadline = time.monotonic() + timeout
    while held_modifier():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.03)
    return True


def foreground_window() -> int:
    """正在打字的窗口的句柄；取不到（比如正在切换）返回 0。"""
    if sys.platform == "linux":
        from .linux import x11

        return x11.foreground_window()
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetForegroundWindow.restype = wintypes.HWND
        return int(user32.GetForegroundWindow() or 0)
    except Exception:  # noqa: BLE001
        return 0


def foreground_is_mine() -> bool:
    """正在打字的窗口是不是 LCSAY 自己的。"""
    if sys.platform == "linux":
        from .linux import x11

        return x11.foreground_is_mine()
    try:
        import ctypes
        import os
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.c_void_p]
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
        return pid.value == os.getpid()
    except Exception:  # noqa: BLE001
        return False


def send_ctrl_v() -> bool:
    """向前台窗口发一次 Ctrl+V（keybd_event，够用且不需要额外依赖）。"""
    if sys.platform == "linux":
        from .linux import x11

        return x11.send_ctrl_v()
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        VK_CONTROL, VK_V = 0x11, 0x56
        KEYEVENTF_KEYUP = 0x0002
        user32.keybd_event(VK_CONTROL, 0, 0, 0)
        user32.keybd_event(VK_V, 0, 0, 0)
        user32.keybd_event(VK_V, 0, KEYEVENTF_KEYUP, 0)
        user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
        return True
    except Exception as exc:  # noqa: BLE001
        log.info("发送 Ctrl+V 失败：%s", exc)
        return False


def paste_text(text: str, delay_ms: int = 250, restore: bool = False, window: int = 0) -> bool:
    """把文本写进剪贴板，停顿一下再粘到当前前台窗口。

    为什么要 delay：写剪贴板是同步的，但目标窗口（VRChat/浏览器）拿焦点后
    处理粘贴有一小段延迟；不等待时第一次粘贴常常粘出旧内容。
    `window`：只贴进这个窗口，等的时候切走了就不贴，返回 False。
    """
    if not (text or "").strip():
        return False
    with CLIPBOARD:
        if not set_clipboard(text):
            return False
        if delay_ms > 0:
            time.sleep(delay_ms / 1000.0)
        sent = (wait_release(RELEASE_WAIT_S)
                and (not window or foreground_window() == window) and send_ctrl_v())
        if sent:
            time.sleep(PASTE_READ_S)
        return sent


class HistoryLog:
    """把每条 (译文, 原文) 追加到 JSONL，供事后检索。"""

    def __init__(self, path=None, limit: int = 0) -> None:
        self.path = path or history_path()
        self.limit = limit
        self._lock = threading.Lock()
        self._hardened = False

    def append(self, dst: str, src: str, target_lang: str = "") -> None:
        record = {"ts": round(time.time(), 3), "dst": dst, "src": src, "lang": target_lang}
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            try:
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
                if not self._hardened:
                    # 历史里是用户说过的每一句话：只给本人（+ SYSTEM / 管理员）读。
                    # 与配置文件同一套 ACL 收紧，每个会话只做一次。
                    self._hardened = True
                    harden(self.path)
            except OSError as exc:
                log.info("写历史失败：%s", exc)

    def tail(self, n: int = 200) -> list[dict]:
        try:
            with open(self.path, encoding="utf-8") as fh:
                lines = fh.readlines()[-n:]
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out
