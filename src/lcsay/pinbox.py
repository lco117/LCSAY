"""扬声器通道窗口：一条只往下长的聊天流。

与底部悬浮条（`overlay.OverlayBar`）的分工：

- 底部悬浮条服务**麦克风**：边说边出字（滚动重解码）+ 电平条。
- 这个窗口服务**扬声器通道**：一句一句往下追加，像直播间聊天室。

历史是**无限**的：新句贴着底部出现，往上翻用滚轮或右侧滚动条；用户正在往上
翻的时候，新内容不会把视口拽回底部（只有停在底部才自动跟随）。
× 关窗时历史一起丢掉 —— 这个窗口不是聊天记录，它只表示「刚才那几句」。

窗口本身：无边框、半透明、圆角、置顶、可拖动（拖完把坐标存回设置）。
不做鼠标穿透 —— 这个窗口的主要交互就是拖动它，穿透了就没法拖。
"""

from __future__ import annotations

import ctypes
import logging
import math
import time
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar

from .i18n import tr
from .theme import DARK, LIGHT, IconButton, Palette

log = logging.getLogger("pinbox")

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

#: 固定窗口专用的底色。不跟主界面卡片同色：两个都是深灰时，用户分不清
#: 哪一块是"正在翻译的窗口"、哪一块是程序自己的界面。
BACKDROP = {"dark": "#2f3944", "light": "#dfe4ea"}

DEFAULT_WIDTH = 520
DEFAULT_LINE_HEIGHT = 22
DEFAULT_LINES = 10            # 默认十行字：一屏能同时看见提问和回答
FONT_FAMILY = "Microsoft YaHei UI"

TITLE_HEIGHT = 20
PAD = 12
TOP_MARGIN = 6
BOTTOM_MARGIN = 10
MIN_WIDTH = 280
MIN_HEIGHT = 120
EDGE = 5                 # 边框缩放的抓取宽度（px）
SCROLLBAR_W = 8


def _height_for_lines(lines: int, line_height: int = DEFAULT_LINE_HEIGHT) -> int:
    """把「几行字」换算成窗口高度。

    标题栏 + 上下留白 + n 行正文。默认 10 行（约 260 px）：一屏能同时看见
    提问和回答，又不至于挡住半个游戏画面。
    """
    rows = max(1, int(lines))
    return (TOP_MARGIN + TITLE_HEIGHT + 4 + rows * int(line_height)
            + BOTTOM_MARGIN)


def default_size() -> tuple[int, int]:
    """默认窗口尺寸：宽度沿用现在的 520，高度按十行字算。

    设置里存的是「像素尺寸」而不是「几行」：用户拖过窗口之后，字体再变也不会
    把窗口弹回去 —— 尺寸是他自己定的，字大一点就滚一点。
    """
    return DEFAULT_WIDTH, _height_for_lines(DEFAULT_LINES)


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


@dataclass
class PinStyle:
    """窗口的显示配置（齿轮菜单 + 设置页共用同一份）。

    落盘的是这一整个 dataclass：字体、行高、透明度、时间戳、配色、历史条数，
    以及用户拖出来的窗口尺寸。「字号改了但窗口还是原来那么高」是这类悬浮窗
    最常见的抱怨，所以尺寸跟样式放在一起保存。
    """

    font_family: str = FONT_FAMILY
    font_size: int = 11
    line_height: int = DEFAULT_LINE_HEIGHT
    opacity: float = 0.92
    show_time: bool = True
    show_scrollbar: bool = True
    theme: str = "auto"          # auto（跟随主界面）| dark | light
    history_limit: int = 0       # 0 = 无限历史
    width: int = DEFAULT_WIDTH
    height: int = 0              # 0 = 按 lines 算（首次创建时填上）

    def normalized(self) -> PinStyle:
        """把越界值拉回可用范围。手工改配置文件改坏了也不至于开不出窗口。"""
        family = str(self.font_family or "").strip() or FONT_FAMILY
        size = max(8, min(32, int(self.font_size or 11)))
        line = int(self.line_height or 0) or (size + 9)
        line = max(size + 4, min(64, line))
        height = max(MIN_HEIGHT, int(self.height or 0)) if self.height else 0
        return PinStyle(
            font_family=family,
            font_size=size,
            line_height=line,
            opacity=max(0.25, min(1.0, float(self.opacity or 0.92))),
            show_time=bool(self.show_time),
            show_scrollbar=bool(self.show_scrollbar),
            theme=(self.theme if self.theme in ("auto", "dark", "light") else "auto"),
            history_limit=max(0, int(self.history_limit or 0)),
            width=max(MIN_WIDTH, int(self.width or DEFAULT_WIDTH)),
            height=height,
        )

    def to_dict(self) -> dict:
        return {
            "font_family": self.font_family,
            "font_size": self.font_size,
            "line_height": self.line_height,
            "opacity": self.opacity,
            "show_time": self.show_time,
            "show_scrollbar": self.show_scrollbar,
            "theme": self.theme,
            "history_limit": self.history_limit,
            "width": self.width,
            "height": self.height,
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> PinStyle:
        """从设置里读回来。缺字段/坏值都退回默认，绝不因为样式把窗口挡住。"""
        base = cls()
        if not isinstance(data, dict):
            return base
        for key in base.to_dict():
            if key in data:
                try:
                    setattr(base, key, data[key])
                except (TypeError, ValueError):
                    pass
        try:
            return base.normalized()
        except (TypeError, ValueError):
            return cls()


class PinBox:
    """一个可拖动、可缩放的聊天式文本窗。`append()` 线程安全（内部排到 Tk 主线程）。"""

    def __init__(self, root: tk.Misc, palette: Palette = DARK, title: str = "扬声器通道",
                 x: int = 16, y: int = 16, lines: int = DEFAULT_LINES,
                 width: int = DEFAULT_WIDTH, opacity: float = 0.92,
                 show_time: bool = True,
                 on_move: Callable[[int, int], None] | None = None,
                 on_resize: Callable[[int, int], None] | None = None,
                 on_close: Callable[[], None] | None = None,
                 style: PinStyle | None = None,
                 on_style_change: Callable[[PinStyle], None] | None = None) -> None:
        self.root = root
        self.palette = palette
        self.title = title
        self.on_move = on_move
        self.on_resize = on_resize
        self.on_close = on_close
        self.on_style_change = on_style_change

        self.style = (style.normalized() if style is not None
                      else PinStyle(width=max(MIN_WIDTH, int(width)),
                                    opacity=opacity, show_time=show_time,
                                    ).normalized())
        if self.style.height <= 0:
            self.style.height = _height_for_lines(lines, self.style.line_height)
        self.width = self.style.width
        self.height = self.style.height

        #: 历史：三条队列永远同长，清空要一起清。
        self._lines: list[str] = []
        self._times: list[float] = []
        self._kinds: list[str] = []          # normal / note / error
        self._rendered = 0                   # 已经画进 Text 的行数（增量追加用）
        self._need_full = False
        #: 实时字幕的「当前这一句」：只占窗口最后一块，不进历史。
        self._live = ""
        self._live_tentative = ""
        #: 视口是否贴着底部。用户往上翻时就该停下来，不要被新行拽回去。
        self._follow = True
        self._drag: tuple[int, int] | None = None
        self._resize: dict | None = None
        self._hover_edge: str | None = None
        self._closed = False
        self._style_win: tk.Toplevel | None = None

        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self._apply_alpha()
        bg = self._bg
        self.win.configure(bg=bg)
        self.win.geometry(f"{self.width}x{self.height}+{int(x)}+{int(y)}")

        self.title_label = tk.Label(
            self.win, text=title, bg=bg, fg=self._view_palette.text_dim,
            anchor="w", font=(self.style.font_family, 9), padx=0, pady=0)
        self.text = tk.Text(
            self.win, bg=bg, fg=self._view_palette.text, bd=0,
            highlightthickness=0, wrap="word", cursor="arrow",
            font=(self.style.font_family, self.style.font_size),
            padx=PAD, pady=0)
        self.text.configure(state="disabled")
        self.scroll = tk.Scrollbar(
            self.win, orient="vertical", command=self.text.yview,
            width=SCROLLBAR_W, bd=0, relief="flat", highlightthickness=0,
            troughcolor=bg, bg=self._view_palette.surface_alt,
            activebackground=self._view_palette.text_dim,
            elementborderwidth=0)
        self.text.configure(yscrollcommand=self._on_yview)

        for widget in (self.win, self.title_label, self.text):
            widget.bind("<Button-1>", self._on_press)
            widget.bind("<B1-Motion>", self._on_drag)
            widget.bind("<ButtonRelease-1>", self._on_release)
            widget.bind("<Button-3>", lambda _e: self._close_menu())
            widget.bind("<MouseWheel>", self._on_wheel)
        self.win.bind("<Motion>", self._on_motion)
        self.title_label.bind("<Motion>", self._on_motion)
        self.text.bind("<Motion>", self._on_motion)
        self.win.bind("<Leave>", self._on_leave_window)

        self._configure_tags()

        # 齿轮：字号 / 行高 / 透明度 / 配色 / 历史条数。改动立刻生效并落盘。
        self.gear_btn = IconButton(self.win, "gear", self.open_style_menu,
                                   self._view_palette, size=18, bg=bg,
                                   tooltip=tr("窗口显示设置"))
        # 复制：把窗口里的内容整块拷走（顺序与显示一致）
        self.copy_btn = IconButton(self.win, "copy", self.copy_all, self._view_palette,
                                   size=18, bg=bg, tooltip=tr("复制窗口内容"))
        self.close_label = tk.Label(
            self.win, text="×", bg=bg, fg=self._view_palette.text_dim, bd=0,
            font=(self.style.font_family, 12, "bold"), cursor="hand2", padx=0, pady=0)
        self.close_label.bind("<Button-1>", lambda _e: self.close())
        self.close_label.bind("<Enter>",
                              lambda _e: self.close_label.configure(
                                  fg=self._view_palette.danger))
        self.close_label.bind("<Leave>",
                              lambda _e: self.close_label.configure(
                                  fg=self._view_palette.text_dim))

        self._layout()
        self._toolwindow()
        self._apply_round_region()
        self._redraw()
        self.win.deiconify()

    # ---------- 外观 ----------
    @property
    def _view_palette(self) -> Palette:
        mode = (self.style.theme or "auto").lower()
        if mode == "light":
            return LIGHT
        if mode == "dark":
            return DARK
        return self.palette

    @property
    def _bg(self) -> str:
        view = self._view_palette
        return BACKDROP.get(view.name, view.surface)

    def _apply_alpha(self) -> None:
        try:
            self.win.attributes("-alpha", self.style.opacity)
        except Exception:  # noqa: BLE001
            pass

    def _font(self) -> tuple:
        return (self.style.font_family, self.style.font_size)

    def _configure_tags(self) -> None:
        view = self._view_palette
        self.text.tag_configure("error", foreground=view.danger)
        self.text.tag_configure("note", foreground=view.text_dim)
        self.text.tag_configure("time", foreground=view.text_dim,
                                font=(self.style.font_family,
                                      max(8, self.style.font_size - 2)))
        self.text.tag_configure("live", foreground=view.accent)
        self.text.tag_configure("line", spacing1=2,
                                spacing3=max(0, self.style.line_height
                                             - self.style.font_size - 8))

    def _layout(self) -> None:
        """按当前宽高摆放所有子控件。

        place 而不是 pack：无边框窗口要自己算坐标，resize 时这些坐标全都要重算，
        pack 那套增量布局在这里反而更难对齐。
        """
        w, h = self.width, self.height
        title_y = TOP_MARGIN
        content_top = TOP_MARGIN + TITLE_HEIGHT + 4
        content_bottom = h - BOTTOM_MARGIN
        if content_bottom <= content_top:
            content_bottom = content_top + 1
        buttons_w = 26 * 3 + 4
        self.title_label.place(x=PAD, y=title_y, height=TITLE_HEIGHT,
                               width=max(40, w - PAD - buttons_w - PAD))
        self.close_label.place(x=w - 26, y=title_y - 1, width=20, height=TITLE_HEIGHT + 2)
        self.copy_btn.place(x=w - 26 * 2, y=title_y - 1)
        self.gear_btn.place(x=w - 26 * 3, y=title_y - 1)
        sb_w = SCROLLBAR_W if self.style.show_scrollbar else 0
        if sb_w:
            self.scroll.place(x=w - sb_w, y=content_top, width=sb_w,
                              height=content_bottom - content_top)
        else:
            self.scroll.place_forget()
        self.text.place(x=0, y=content_top, width=w - sb_w,
                        height=content_bottom - content_top)
        self._layout_live(content_top, content_bottom, w - sb_w)

    def _layout_live(self, content_top: int, content_bottom: int, width: int) -> None:
        """实时字幕那一行：贴在窗口底部，历史区跟着缩。

        一行字没有时把这块整个收掉 —— 空着一条灰线看着像没画完。
        """
        live_h = 0 if not self._live_text() else self._live_height(width)
        if live_h:
            self.live_label.place(x=PAD, y=content_bottom - live_h,
                                  width=max(40, width - PAD * 2), height=live_h)
            self.text.place_configure(height=max(20, content_bottom - content_top
                                                 - live_h - 2))
        else:
            try:
                self.live_label.place_forget()
            except Exception:  # noqa: BLE001
                pass
            self.text.place_configure(height=max(20, content_bottom - content_top))

    def _live_height(self, width: int) -> int:
        """实时行需要几行才装得下（按字宽估，不触发一次几何计算）。"""
        text = self._live_text()
        usable = max(60, width - PAD * 2)
        try:
            measure = self._measure_font()
            width_px = measure.measure(text)
        except Exception:  # noqa: BLE001
            width_px = len(text) * self.style.font_size
        rows = max(1, min(4, math.ceil(width_px / usable) + text.count(chr(10))))
        return rows * self.style.line_height + 4

    def _measure_font(self):
        """量字宽用的字体对象：每 400 ms 建一个太浪费，缓存到样式的字体上。"""
        key = (self.style.font_family, self.style.font_size)
        cached = getattr(self, "_measure", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        from tkinter import font as tkfont

        font = tkfont.Font(family=self.style.font_family, size=self.style.font_size)
        self._measure = (key, font)
        return font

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
            gdi32 = ctypes.windll.gdi32
            user32 = ctypes.windll.user32
            region = gdi32.CreateRoundRectRgn(0, 0, self.width + 1, self.height + 1, 14, 14)
            if region and not user32.SetWindowRgn(self._toplevel_hwnd(), region, True):
                gdi32.DeleteObject(region)
        except Exception:  # noqa: BLE001
            pass

    def _ensure_live_label(self) -> None:
        """实时字幕行（最后一句正在听的话）。只有真的有字时才 place 出来。"""
        if getattr(self, "live_label", None) is not None:
            return
        self.live_label = tk.Label(
            self.win, text="", bg=self._bg, fg=self._view_palette.accent,
            anchor="w", justify="left", bd=0, padx=PAD, pady=2,
            font=(self.style.font_family, self.style.font_size))

    def configure_style(self, palette: Palette | None = None) -> None:
        """换主界面主题：只在 theme=auto 时换底色，用户自己选过配色就不动。"""
        if palette is not None:
            self.palette = palette
        self.apply_style()

    def apply_style(self, style: PinStyle | None = None) -> None:
        """把（新的或当前的）显示配置整体应用一遍：字体、行高、透明度、配色。"""
        if style is not None:
            self.style = style.normalized()
            if self.style.height <= 0:
                self.style.height = self.height
        if self._closed:
            return
        bg = self._bg
        try:
            self.win.configure(bg=bg)
            self.title_label.configure(bg=bg, fg=self._view_palette.text_dim)
            self.text.configure(bg=bg, fg=self._view_palette.text, font=self._font())
            self.scroll.configure(troughcolor=bg,
                                  bg=self._view_palette.surface_alt,
                                  activebackground=self._view_palette.text_dim)
            self.copy_btn.configure(bg=bg)
            self.gear_btn.configure(bg=bg)
            self.close_label.configure(bg=bg, fg=self._view_palette.text_dim)
            if getattr(self, "live_label", None) is not None:
                self.live_label.configure(bg=bg, fg=self._view_palette.accent,
                                          font=self._font())
        except Exception:  # noqa: BLE001
            pass
        self._configure_tags()
        self._apply_alpha()
        self._need_full = True
        self._flush()
        self._layout()

    # ---------- 几何：拖动 / 缩放 ----------
    def _edge_at(self, x_root: int, y_root: int) -> str | None:
        """指针落在哪条边上（'n' / 's' / 'e' / 'w' 的组合），中间返回 None。"""
        x = x_root - self.win.winfo_x()
        y = y_root - self.win.winfo_y()
        if x < -2 or y < -2 or x > self.width + 2 or y > self.height + 2:
            return None
        edge = ""
        if y <= EDGE:
            edge += "n"
        elif y >= self.height - EDGE:
            edge += "s"
        if x <= EDGE:
            edge += "w"
        elif x >= self.width - EDGE:
            edge += "e"
        return edge or None

    #: 边框抓取方向 → 系统光标名（Windows 的 Tk 认这几个 size_*）
    _CURSORS: ClassVar[dict[str, str]] = {
        "n": "size_ns", "s": "size_ns",
        "e": "size_we", "w": "size_we",
        "ne": "size_ne_sw", "sw": "size_ne_sw",
        "nw": "size_nw_se", "se": "size_nw_se",
    }

    def _on_motion(self, event) -> None:
        edge = self._edge_at(event.x_root, event.y_root)
        if edge == self._hover_edge:
            return
        self._hover_edge = edge
        cursor = self._CURSORS.get(edge or "", "")
        try:
            self.win.configure(cursor=cursor or "")
            self.title_label.configure(cursor=cursor or "")
            self.text.configure(cursor=cursor or "arrow")
        except Exception:  # noqa: BLE001
            pass

    def _on_leave_window(self, _event) -> None:
        self._hover_edge = None
        try:
            self.win.configure(cursor="")
            self.title_label.configure(cursor="")
        except Exception:  # noqa: BLE001
            pass

    def _on_press(self, event) -> None:
        edge = self._edge_at(event.x_root, event.y_root)
        if edge:
            self._resize = {"edge": edge, "x": event.x_root, "y": event.y_root,
                            "w": self.width, "h": self.height,
                            "wx": self.win.winfo_x(), "wy": self.win.winfo_y()}
            self._drag = None
            return
        self._drag = (event.x_root - self.win.winfo_x(),
                      event.y_root - self.win.winfo_y())

    def _on_drag(self, event) -> None:
        if self._resize is not None:
            self._resize_to(event)
            return
        if self._drag is None:
            return
        x = event.x_root - self._drag[0]
        y = event.y_root - self._drag[1]
        try:
            self.win.geometry(f"+{x}+{y}")
        except Exception:  # noqa: BLE001
            pass

    def _resize_to(self, event) -> None:
        r = self._resize
        if r is None:
            return
        edge = r["edge"]
        dx = event.x_root - r["x"]
        dy = event.y_root - r["y"]
        w, h, x, y = r["w"], r["h"], r["wx"], r["wy"]
        if "e" in edge:
            w = r["w"] + dx
        if "s" in edge:
            h = r["h"] + dy
        if "w" in edge:
            w = r["w"] - dx
        if "n" in edge:
            h = r["h"] - dy
        if w < MIN_WIDTH:
            w = MIN_WIDTH
            if "w" in edge:
                x = r["wx"] + r["w"] - MIN_WIDTH
        if h < MIN_HEIGHT:
            h = MIN_HEIGHT
            if "n" in edge:
                y = r["wy"] + r["h"] - MIN_HEIGHT
        self.apply_geometry(w, h, x, y)

    def apply_geometry(self, width: int, height: int,
                       x: int | None = None, y: int | None = None) -> None:
        """改窗口尺寸（可选同时改位置），并重算布局与圆角区域。"""
        width = max(MIN_WIDTH, int(width))
        height = max(MIN_HEIGHT, int(height))
        if (width, height) == (self.width, self.height) and x is None and y is None:
            return
        self.width, self.height = width, height
        self.style.width, self.style.height = width, height
        pos = (f"+{int(x)}+{int(y)}" if x is not None and y is not None
               else f"+{self.win.winfo_x()}+{self.win.winfo_y()}")
        try:
            self.win.geometry(f"{width}x{height}{pos}")
        except Exception:  # noqa: BLE001
            return
        self._layout()
        self._apply_round_region()
        self._keep_bottom()

    def _on_release(self, _event) -> None:
        resized = self._resize is not None
        self._resize = None
        self._drag = None
        if resized:
            self._notify_resize()
            return
        if self.on_move is not None:
            try:
                self.on_move(self.win.winfo_x(), self.win.winfo_y())
            except Exception as exc:  # noqa: BLE001
                log.info("保存固定窗位置失败：%s", exc)

    def _notify_resize(self) -> None:
        if self.on_style_change is not None:
            try:
                self.on_style_change(self.style)
            except Exception as exc:  # noqa: BLE001
                log.info("保存窗口尺寸失败：%s", exc)
        if self.on_resize is not None:
            try:
                self.on_resize(self.width, self.height)
            except Exception as exc:  # noqa: BLE001
                log.info("窗口缩放回调失败：%s", exc)

    def _close_menu(self) -> None:
        """右键：临时隐藏（设置里仍然是开着的，下次启动还会出现）。"""
        self.hide()

    # ---------- 内容 ----------
    def _trim_history(self) -> None:
        limit = int(self.style.history_limit or 0)
        if limit <= 0 or len(self._lines) <= limit:
            return
        drop = len(self._lines) - limit
        self._lines = self._lines[drop:]
        self._times = self._times[drop:]
        self._kinds = self._kinds[drop:]
        self._need_full = True          # 前面被切掉了，只能整块重画

    def _post(self, fn) -> None:
        if self._closed:
            return
        try:
            self.root.after(0, fn)
        except Exception:  # noqa: BLE001
            pass                                  # 窗口已经销毁

    def append(self, text: str, meta: dict | None = None, kind: str = "normal") -> None:
        """追加一行。kind: normal / note / error（error 用红字）。"""
        item = cap_text(text)
        if not item:
            return
        ts = (meta or {}).get("ts")
        self._lines.append(item)
        self._times.append(float(ts) if ts is not None else time.time())
        self._kinds.append(kind)
        self._trim_history()
        self._post(self._flush)

    def set_status(self, text: str) -> None:
        if self._closed:
            return
        try:
            self.root.after(0, lambda: self.title_label.configure(
                text=f"{self.title} · {text}"))
        except Exception:  # noqa: BLE001
            pass

    # ---------- 实时字幕（当前这一句） ----------
    def _live_text(self) -> str:
        """实时行的内容：**只显示已经确定的部分**。

        `RollingStreamASR` 给的 stable 是相邻两次解码的最长公共前缀 —— 那才是
        「确定」。还在猜的 tentative 只在整句都还没稳定时顶一下位置（浅色），
        免得窗口看起来像卡住了；一旦有稳定内容就立刻换回它，不多显示一个字。
        """
        stable = (self._live or "").strip()
        return stable or (self._live_tentative or "").strip()

    def set_live(self, stable: str, tentative: str = "") -> None:
        """实时行：已经确定的那半句正常显示，还在猜的一半用浅色。

        `RollingStreamASR` 每 step_ms 给一次 `(stable, tentative)`，稳定部分是
        相邻两次解码的最长公共前缀，所以这里**只追加不重画历史**。
        """
        self._live = (stable or "").strip()
        self._live_tentative = (tentative or "").strip()
        if not self._live and not self._live_tentative:
            self.clear_live()
            return
        self._post(self._render_live)

    def clear_live(self) -> None:
        """一句话定稿（或识别停了）：把实时行收掉。"""
        self._live = ""
        self._live_tentative = ""
        if self._closed:
            return
        self._post(self._render_live)

    def _render_live(self) -> None:
        if self._closed:
            return
        self._ensure_live_label()
        view = self._view_palette
        stable = (self._live or "").strip()
        try:
            self.live_label.configure(
                text=self._live_text(), bg=self._bg,
                fg=view.accent if stable else view.text_dim,
                font=(self.style.font_family, self.style.font_size,
                      "bold" if stable else "normal"))
        except Exception:  # noqa: BLE001
            pass
        self._layout()

    def _on_yview(self, first, last) -> None:
        try:
            self.scroll.set(first, last)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._follow = float(last) >= 0.999
        except (TypeError, ValueError):
            self._follow = True

    def _on_wheel(self, event) -> str:
        steps = int(event.delta / 120) if getattr(event, "delta", 0) else 0
        if not steps:
            steps = 1 if getattr(event, "delta", 0) > 0 else -1
        try:
            self.text.yview_scroll(-steps, "units")
        except Exception:  # noqa: BLE001
            pass
        return "break"

    def _keep_bottom(self) -> None:
        if self._follow:
            try:
                self.text.see("end")
            except Exception:  # noqa: BLE001
                pass

    def _flush(self) -> None:
        """把还没画的行补进 Text。整块重画只在裁剪/换样式时才发生。"""
        if self._closed:
            return
        try:
            if self._need_full or self._rendered > len(self._lines):
                self._redraw()
                return
            if self._rendered >= len(self._lines):
                return
            self.text.configure(state="normal")
            self._insert_rows(self._rendered, len(self._lines))
            self.text.configure(state="disabled")
            self._rendered = len(self._lines)
            self._keep_bottom()
        except Exception:  # noqa: BLE001
            pass

    def _insert_rows(self, start: int, stop: int) -> None:
        kinds = self._kinds + ["normal"] * (len(self._lines) - len(self._kinds))
        times = self._times + [0.0] * (len(self._lines) - len(self._times))
        for index in range(max(0, start), max(0, stop)):
            line = self._lines[index]
            kind = kinds[index] if index < len(kinds) else "normal"
            ts = times[index] if index < len(times) else 0.0
            tag = kind if kind in ("error", "note") else "line"
            prefix = stamp(ts) if self.style.show_time else ""
            if prefix:
                self.text.insert("end", prefix + "  ", "time")
            self.text.insert("end", line, tag)
            self.text.insert("end", chr(10))

    def _redraw(self) -> None:
        if self._closed:
            return
        try:
            self.text.configure(state="normal")
            self.text.delete("1.0", "end")
            self._insert_rows(0, len(self._lines))
            self.text.configure(state="disabled")
            self._rendered = len(self._lines)
            self._need_full = False
            self._keep_bottom()
        except Exception:  # noqa: BLE001
            pass

    # ---------- 齿轮：显示设置 ----------
    def open_style_menu(self) -> None:
        """右上角齿轮：一份「窗口显示设置」小面板，改完立刻生效并落盘。

        不用 tk.Menu：这里要滑块和数字框（字号、行高、透明度），菜单装不下。
        面板是独立 Toplevel、置顶、无边框，位置贴着齿轮按钮，按 Esc 或「完成」收掉。
        """
        if self._closed:
            return
        if self._style_win is not None:
            self._close_style_menu()
            return
        view = self._view_palette
        bg = view.surface
        win = tk.Toplevel(self.win)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=view.border)
        self._style_win = win

        body = tk.Frame(win, bg=bg)
        body.pack(fill="both", expand=True, padx=1, pady=1)

        head = tk.Frame(body, bg=bg)
        head.pack(fill="x", padx=10, pady=(8, 2))
        tk.Label(head, text=tr("窗口显示设置"), bg=bg, fg=view.text,
                 font=(self.style.font_family, 10, "bold")).pack(side="left")
        done = tk.Label(head, text=tr("完成"), bg=bg, fg=view.accent, cursor="hand2",
                        font=(self.style.font_family, 9))
        done.pack(side="right")
        done.bind("<Button-1>", lambda _e: self._close_style_menu())

        grid = tk.Frame(body, bg=bg)
        grid.pack(fill="both", expand=True, padx=10, pady=6)
        grid.columnconfigure(1, weight=1)

        def row_label(text: str, row: int) -> None:
            tk.Label(grid, text=text, bg=bg, fg=view.text_dim, anchor="w",
                     font=(self.style.font_family, 9)).grid(
                row=row, column=0, sticky="w", pady=3, padx=(0, 8))

        # 字号
        row_label(tr("字号"), 0)
        size_var = tk.IntVar(value=self.style.font_size)
        size_box = tk.Spinbox(grid, from_=8, to=32, width=6, textvariable=size_var,
                              bg=view.surface_alt, fg=view.text, bd=0,
                              buttonbackground=view.surface_alt,
                              highlightthickness=0, relief="flat")
        size_box.grid(row=0, column=1, sticky="w", pady=3)

        # 行高：只影响每行间距，跟字号分开是刻意的（游戏里字大一点、行距紧一点）
        row_label(tr("行高像素"), 1)
        line_var = tk.IntVar(value=self.style.line_height)
        tk.Spinbox(grid, from_=12, to=64, width=6, textvariable=line_var,
                   bg=view.surface_alt, fg=view.text, bd=0,
                   buttonbackground=view.surface_alt,
                   highlightthickness=0, relief="flat").grid(
            row=1, column=1, sticky="w", pady=3)

        # 不透明度
        row_label(tr("不透明度"), 2)
        alpha_var = tk.DoubleVar(value=self.style.opacity)
        tk.Scale(grid, from_=0.3, to=1.0, resolution=0.02, orient="horizontal",
                 variable=alpha_var, bg=bg, fg=view.text, troughcolor=view.track,
                 highlightthickness=0, bd=0, length=140,
                 sliderrelief="flat").grid(row=2, column=1, sticky="we", pady=1)

        # 历史条数
        row_label(tr("历史条数（0=无限）"), 3)
        hist_var = tk.IntVar(value=self.style.history_limit)
        tk.Spinbox(grid, from_=0, to=9999, width=6, textvariable=hist_var,
                   bg=view.surface_alt, fg=view.text, bd=0,
                   buttonbackground=view.surface_alt,
                   highlightthickness=0, relief="flat").grid(
            row=3, column=1, sticky="w", pady=3)

        # 配色
        row_label(tr("配色"), 4)
        theme_var = tk.StringVar(value=self.style.theme)
        from tkinter import ttk as _ttk

        theme_combo = _ttk.Combobox(grid, textvariable=theme_var, state="readonly",
                                    width=10, values=["auto", "dark", "light"])
        theme_combo.grid(row=4, column=1, sticky="w", pady=3)

        # 两个开关
        time_var = tk.BooleanVar(value=self.style.show_time)
        bar_var = tk.BooleanVar(value=self.style.show_scrollbar)
        tk.Checkbutton(grid, text=tr("显示时间戳"), variable=time_var, bg=bg,
                       fg=view.text, selectcolor=view.surface_alt,
                       activebackground=bg, activeforeground=view.text,
                       highlightthickness=0, bd=0,
                       font=(self.style.font_family, 9)).grid(
            row=5, column=0, columnspan=2, sticky="w")
        tk.Checkbutton(grid, text=tr("显示滚动条"), variable=bar_var, bg=bg,
                       fg=view.text, selectcolor=view.surface_alt,
                       activebackground=bg, activeforeground=view.text,
                       highlightthickness=0, bd=0,
                       font=(self.style.font_family, 9)).grid(
            row=6, column=0, columnspan=2, sticky="w")

        foot = tk.Frame(body, bg=bg)
        foot.pack(fill="x", padx=10, pady=(2, 8))
        reset = tk.Label(foot, text=tr("恢复默认"), bg=bg, fg=view.text_dim,
                         cursor="hand2", font=(self.style.font_family, 9))
        reset.pack(side="left")

        def commit(*_e) -> None:
            self.style.font_size = int(size_var.get() or 11)
            self.style.line_height = int(line_var.get() or 22)
            self.style.opacity = float(alpha_var.get() or 0.92)
            self.style.history_limit = max(0, int(hist_var.get() or 0))
            self.style.theme = str(theme_var.get() or "auto")
            self.style.show_time = bool(time_var.get())
            self.style.show_scrollbar = bool(bar_var.get())
            self.apply_style(self.style)        # 顺带做一次钳制
            if self.on_style_change is not None:
                try:
                    self.on_style_change(self.style)
                except Exception as exc:  # noqa: BLE001
                    log.info("保存窗口样式失败：%s", exc)

        def do_reset() -> None:
            fresh = PinStyle(width=self.width, height=self.height)
            size_var.set(fresh.font_size)
            line_var.set(fresh.line_height)
            alpha_var.set(fresh.opacity)
            hist_var.set(fresh.history_limit)
            theme_var.set(fresh.theme)
            time_var.set(fresh.show_time)
            bar_var.set(fresh.show_scrollbar)
            commit()

        reset.bind("<Button-1>", lambda _e: do_reset())
        for widget in (size_box,):
            widget.bind("<FocusOut>", commit)
        for var in (size_var, line_var, alpha_var, hist_var):
            var.trace_add("write", lambda *_a: commit())
        theme_var.trace_add("write", lambda *_a: commit())
        time_var.trace_add("write", lambda *_a: commit())
        bar_var.trace_add("write", lambda *_a: commit())
        win.bind("<Escape>", lambda _e: self._close_style_menu())

        # 位置：贴着齿轮按钮的下方；超出屏幕就往上翻
        try:
            win.update_idletasks()
            px = self.win.winfo_x() + max(0, self.width - win.winfo_reqwidth() - 4)
            py = self.win.winfo_y() + TOP_MARGIN + TITLE_HEIGHT + 4
            win.geometry(f"+{int(px)}+{int(py)}")
        except Exception:  # noqa: BLE001
            pass
        try:
            win.lift()
        except Exception:  # noqa: BLE001
            pass

    def _close_style_menu(self) -> None:
        win, self._style_win = self._style_win, None
        if win is not None:
            try:
                win.destroy()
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
            prefix = stamp(ts) if self.style.show_time else ""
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

    @property
    def lines(self) -> list[str]:
        """窗口里现有的行（按显示顺序，最旧在最上面）。"""
        return list(self._lines)

    def clear(self) -> None:
        """清空历史与实时行。× 关窗时也走这里。"""
        self._lines = []
        self._times = []
        self._kinds = []
        self._rendered = 0
        self._need_full = False
        self._live = ""
        self._live_tentative = ""
        if not self._closed:
            self._post(self._redraw)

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
        self._close_style_menu()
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
        """点标题栏右端的 ×：历史一起清掉，窗口收掉，再通知界面。

        历史不做持久化，也不留给下一次：这个窗口只代表「刚才那几句」，
        重新打开应该是干净的。
        """
        self.clear()
        self.destroy()
        if self.on_close is not None:
            try:
                self.on_close()
            except Exception as exc:            # noqa: BLE001 - 关窗口失败不能弹异常
                log.info("固定窗口关闭回调失败：%s", exc)

    def destroy(self) -> None:
        self._close_style_menu()
        self._closed = True
        for widget in (self.win,):
            try:
                widget.destroy()
            except Exception:  # noqa: BLE001
                pass
