"""左上角固定窗口：扬声器通道的定稿字幕。

与底部悬浮条（`overlay.OverlayBar`）的分工：

- 底部悬浮条服务**麦克风**：边说边出字（滚动重解码）+ 电平条。
- 这个窗口服务**扬声器通道**：只显示已经定稿的整句，不做边说边改。

"不做实时字幕"是刻意的：扬声器通道里混着音乐、音效、多人说话，
滚动重解码在这种音源上只会不断改写自己的猜测，读起来比晚一秒更难跟。
所以这里只在"一句已经定稿"时追加一行，最新的一条在最上面。

窗口本身：无边框、半透明、圆角、置顶、可拖动（拖完把坐标存回设置）。
不做鼠标穿透 —— 这个窗口的主要交互就是拖动它，穿透了就没法拖。
"""

from __future__ import annotations

import ctypes
import logging
import time
import tkinter as tk
from collections.abc import Callable

from .theme import DARK, IconButton, Palette

log = logging.getLogger("pinbox")

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

#: 固定窗口专用的底色。不跟主界面卡片同色：两个都是深灰时，用户分不清
#: 哪一块是"正在翻译的窗口"、哪一块是程序自己的界面。
BACKDROP = {"dark": "#2f3944", "light": "#dfe4ea"}

DEFAULT_WIDTH = 520
LINE_HEIGHT = 22
TITLE_HEIGHT = 20
PAD = 12


def trim_lines(lines: list[str], max_lines: int) -> list[str]:
    """保留最近 max_lines 条。纯函数，方便测试。"""
    if max_lines <= 0:
        return []
    return list(lines)[-max_lines:]


def push_line(lines: list[str], text: str, max_lines: int) -> list[str]:
    """把一条新字幕压进去，超出的丢掉最旧的。空文本不入列。"""
    item = (text or "").strip()
    if not item:
        return list(lines)
    return trim_lines([*list(lines), item], max_lines)


def stamp(ts: float | int | None) -> str:
    """时间戳 → HH:MM:SS。拿不到就返回空串（宁可不显示，也不要写个 — 进去）。"""
    if ts is None:
        return ""
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return ""


def push_time(times: list[float], ts: float | None, max_lines: int) -> list[float]:
    """与 `push_line` 同步裁剪的时间戳队列：两条队列永远一样长。"""
    if max_lines <= 0:
        return []
    value = float(ts) if ts is not None else time.time()
    return [*list(times), value][-max_lines:]


def cap_text(text: str, limit: int = 220) -> str:
    """单条字幕的字符上限：再长就不是一句话了，窗口也装不下。"""
    item = (text or "").strip()
    if limit > 0 and len(item) > limit:
        return item[: limit - 1] + "…"
    return item


class PinBox:
    """一个可拖动的只读文本窗。`append()` 是线程安全的（内部排到 Tk 主线程）。"""

    def __init__(self, root: tk.Misc, palette: Palette = DARK, title: str = "扬声器通道",
                 x: int = 16, y: int = 16, lines: int = 3, width: int = DEFAULT_WIDTH,
                 opacity: float = 0.92, show_time: bool = True,
                 on_move: Callable[[int, int], None] | None = None,
                 on_close: Callable[[], None] | None = None) -> None:
        self.root = root
        self.palette = palette
        self.title = title
        self.max_lines = max(1, int(lines))
        self.width = max(220, int(width))
        self.opacity = max(0.3, min(1.0, float(opacity)))
        #: 每行前面要不要带 HH:MM:SS。窗口里只留最近几行，没有时间戳时
        #: 「刚才说的是哪一句」完全靠记忆 —— 一场战斗里根本分不清。
        self.show_time = bool(show_time)
        self.on_move = on_move
        self.on_close = on_close
        self._lines: list[str] = []
        #: 与 _lines 一一对应的时间戳（秒）。两条队列总是同长，清空一起清。
        self._times: list[float] = []
        #: 与 _lines 一一对应的行类型：normal / note（灰）/ error（红）。
        #: 识别失败、翻译没出来这类事要在窗口里看得见，不能只写日志。
        self._kinds: list[str] = []
        self._drag: tuple[int, int] | None = None
        self._closed = False

        height = PAD * 2 + TITLE_HEIGHT + LINE_HEIGHT * self.max_lines
        self.height = height
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        try:
            self.win.attributes("-alpha", self.opacity)
        except Exception:  # noqa: BLE001
            pass
        bg = BACKDROP.get(palette.name, palette.surface)
        self._bg = bg
        self.win.configure(bg=bg)
        self.win.geometry(f"{self.width}x{self.height}+{int(x)}+{int(y)}")

        self.title_label = tk.Label(
            self.win, text=title, bg=bg, fg=palette.text_dim,
            anchor="w", font=("Microsoft YaHei UI", 9), padx=PAD, pady=2)
        self.title_label.place(x=0, y=PAD - 4, width=self.width, height=TITLE_HEIGHT)

        self.text = tk.Text(
            self.win, bg=bg, fg=palette.text, bd=0,
            highlightthickness=0, wrap="word", cursor="arrow",
            font=("Microsoft YaHei UI", 11), padx=PAD, pady=0, height=self.max_lines)
        self.text.place(x=0, y=PAD + TITLE_HEIGHT - 2, width=self.width,
                        height=self.height - PAD * 2 - TITLE_HEIGHT + 4)
        self.text.configure(state="disabled")

        for widget in (self.win, self.title_label, self.text):
            widget.bind("<Button-1>", self._on_press)
            widget.bind("<B1-Motion>", self._on_drag)
            widget.bind("<ButtonRelease-1>", self._on_release)
            widget.bind("<Button-3>", lambda _e: self._close_menu())

        self.text.tag_configure("error", foreground=palette.danger)
        self.text.tag_configure("note", foreground=palette.text_dim)
        self.text.tag_configure("time", foreground=palette.text_dim)

        # 复制：把窗口里的内容整块拷走（顺序与显示一致，最新的在上）
        self.copy_btn = IconButton(self.win, "copy", self.copy_all, palette,
                                   size=18, bg=bg, tooltip="复制窗口内容")
        self.copy_btn.place(x=self.width - 56, y=PAD - 5)

        self.close_label = tk.Label(
            self.win, text="×", bg=bg, fg=palette.text_dim, bd=0,
            font=("Microsoft YaHei UI", 12, "bold"), cursor="hand2", padx=0, pady=0)
        self.close_label.place(x=self.width - 28, y=PAD - 6, width=22, height=20)
        self.close_label.bind("<Button-1>", lambda _e: self.close())
        self.close_label.bind("<Enter>", lambda _e: self.close_label.configure(fg=palette.danger))
        self.close_label.bind("<Leave>", lambda _e: self.close_label.configure(fg=palette.text_dim))

        self._toolwindow()
        self._apply_round_region()
        self.win.deiconify()

    # ---------- 外观 ----------
    def _toplevel_hwnd(self) -> int:
        try:
            user32 = ctypes.windll.user32
            hwnd = self.win.winfo_id()
            for _ in range(6):
                parent = user32.GetParent(hwnd)
                if not parent:
                    break
                hwnd = parent
            return hwnd
        except Exception:  # noqa: BLE001
            return self.win.winfo_id()

    def _toolwindow(self) -> None:
        """不占任务栏、点击不抢焦点（否则拖窗口会把游戏切到后台）。"""
        try:
            user32 = ctypes.windll.user32
            hwnd = self._toplevel_hwnd()
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                                  style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
        except Exception:  # noqa: BLE001
            pass

    def _apply_round_region(self) -> None:
        try:
            user32 = ctypes.windll.user32
            gdi32 = ctypes.windll.gdi32
            region = gdi32.CreateRoundRectRgn(0, 0, self.width + 1, self.height + 1, 14, 14)
            if region and not user32.SetWindowRgn(self._toplevel_hwnd(), region, True):
                gdi32.DeleteObject(region)
        except Exception:  # noqa: BLE001
            pass

    def configure_style(self, palette: Palette | None = None) -> None:
        if palette is None:
            return
        self.palette = palette
        bg = BACKDROP.get(palette.name, palette.surface)
        self._bg = bg
        try:
            self.win.configure(bg=bg)
            self.title_label.configure(bg=bg, fg=palette.text_dim)
            self.text.configure(bg=bg, fg=palette.text)
            self.text.tag_configure("error", foreground=palette.danger)
            self.text.tag_configure("note", foreground=palette.text_dim)
            self.text.tag_configure("time", foreground=palette.text_dim)
            self.close_label.configure(bg=bg, fg=palette.text_dim)
        except Exception:  # noqa: BLE001
            pass

    # ---------- 拖动 ----------
    def _on_press(self, event) -> None:
        self._drag = (event.x_root - self.win.winfo_x(), event.y_root - self.win.winfo_y())

    def _on_drag(self, event) -> None:
        if self._drag is None:
            return
        x = event.x_root - self._drag[0]
        y = event.y_root - self._drag[1]
        try:
            self.win.geometry(f"+{x}+{y}")
        except Exception:  # noqa: BLE001
            pass

    def _on_release(self, _event) -> None:
        self._drag = None
        if self.on_move is not None:
            try:
                self.on_move(self.win.winfo_x(), self.win.winfo_y())
            except Exception as exc:  # noqa: BLE001
                log.info("保存固定窗位置失败：%s", exc)

    def _close_menu(self) -> None:
        """右键：临时隐藏（设置里仍然是开着的，下次启动还会出现）。"""
        self.hide()

    # ---------- 内容 ----------
    def append(self, text: str, meta: dict | None = None, kind: str = "normal") -> None:
        """追加一行。kind: normal / note / error（error 用红字）。"""
        item = cap_text(text)
        if not item:
            return
        ts = (meta or {}).get("ts")
        self._lines = push_line(self._lines, item, self.max_lines)
        self._times = push_time(self._times, ts, self.max_lines)
        self._kinds = ([*self._kinds, kind])[-len(self._lines):]
        if self._closed:
            return
        try:
            self.root.after(0, self._redraw)
        except Exception:  # noqa: BLE001
            pass                                  # 窗口已经销毁

    def set_status(self, text: str) -> None:
        if self._closed:
            return
        try:
            self.root.after(0, lambda: self.title_label.configure(text=f"{self.title} · {text}"))
        except Exception:  # noqa: BLE001
            pass

    def _redraw(self) -> None:
        if self._closed:
            return
        try:
            self.text.configure(state="normal")
            self.text.delete("1.0", "end")
            kinds = list(self._kinds) + ["normal"] * (len(self._lines) - len(self._kinds))
            times = list(self._times) + [0.0] * (len(self._lines) - len(self._times))
            # 最新的在最上面：固定窗口不滚动，读的人眼睛不用动
            # 长度已经在上一步补齐；strict=False 是有意的：宁可少画一行，
            # 也不要在一个绘制回调里抛。
            for line, kind, ts in reversed(
                    list(zip(self._lines, kinds, times, strict=False))):
                tag = kind if kind in ("error", "note") else ""
                prefix = stamp(ts) if self.show_time else ""
                if prefix:
                    self.text.insert("end", prefix + "  ", "time")
                self.text.insert("end", line + chr(10), tag or ())
            self.text.configure(state="disabled")
        except Exception:  # noqa: BLE001
            pass

    def copy_all(self) -> bool:
        """把窗口里现有的行整块写进剪贴板。空窗口什么都不做。

        时间戳跟着一起拷：窗口里看到的和粘出去的是同一份东西，
        少了时间戳就分不清哪句是几分钟前的。
        """
        rows = []
        for line, ts in zip(self._lines, self._times + [0.0] * len(self._lines),
                            strict=False):
            prefix = stamp(ts) if self.show_time else ""
            rows.append(f"{prefix}  {line}" if prefix else line)
        text = chr(10).join(rows)
        if not text.strip():
            return False
        try:
            self.win.clipboard_clear()
            self.win.clipboard_append(text)
            self.win.update_idletasks()
        except Exception as exc:                # noqa: BLE001
            log.info("复制窗口内容失败：%s", exc)
            return False
        return True

    def append_error(self, text: str) -> None:
        """红字：识别失败、翻译没出来这类事，直接写在窗口里。"""
        self.append(text, kind="error")

    def append_note(self, text: str) -> None:
        self.append(text, kind="note")

    def clear(self) -> None:
        self._lines = []
        self._times = []
        self._kinds = []
        if not self._closed:
            try:
                self.root.after(0, self._redraw)
            except Exception:  # noqa: BLE001
                pass

    # ---------- 生命周期 ----------
    def move_to(self, x: int, y: int) -> None:
        try:
            self.win.geometry(f"+{int(x)}+{int(y)}")
        except Exception:  # noqa: BLE001
            pass

    def show(self) -> None:
        if self._closed:
            return
        try:
            self.win.deiconify()
            self.win.attributes("-topmost", True)
        except Exception:  # noqa: BLE001
            pass

    def hide(self) -> None:
        if self._closed:
            return
        try:
            self.win.withdraw()
        except Exception:  # noqa: BLE001
            pass

    @property
    def visible(self) -> bool:
        try:
            return bool(self.win.winfo_viewable())
        except Exception:  # noqa: BLE001
            return False

    def close(self) -> None:
        """点标题栏右端的 ×：窗口收掉，并通知界面（扬声器通道要停采集、OCR 要停识别）。"""
        self.destroy()
        if self.on_close is not None:
            try:
                self.on_close()
            except Exception as exc:            # noqa: BLE001 - 关窗口失败不能弹异常
                log.info("固定窗口关闭回调失败：%s", exc)

    def destroy(self) -> None:
        self._closed = True
        for widget in (self.win,):
            try:
                widget.destroy()
            except Exception:  # noqa: BLE001
                pass
