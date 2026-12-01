"""扬声器通道窗口：一条只往下长的聊天流。

与底部悬浮条（`overlay.OverlayBar`）的分工：

- 底部悬浮条服务**麦克风**：边说边出字 + 电平条。
- 这个窗口服务**扬声器通道**：一句一行往下追加，像直播间聊天室。

和悬浮条一样的出字方式：ASR 一直在跑，当前这一句先以「正在确定」的样子出现在
最下面一行（时间戳在最前），静音达标那一刻这一行定格为正式字幕，翻译回来之后
**在它下面**补一行译文 —— 所以一条时间戳通常占两行。翻译慢一点也不挡 ASR，
下一句的 ASR 行照常往下长。

历史是**无限**的：新句贴着底部出现，往上翻用滚轮或右侧滚动条；用户正在往上
翻的时候，新内容不会把视口拽回底部。× 关窗时历史一起丢掉 —— 这个窗口不是
聊天记录，它只表示「刚才那几句」。

窗口本身：无边框、半透明、圆角、置顶、可拖动（拖完把坐标存回设置）、四边四角
可拖拽缩放、右上角齿轮改显示配置。
"""

from __future__ import annotations

import ctypes
import logging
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

#: 译文行比原文行缩进多少 —— 与时间戳同宽，两行才能对齐成一组
INDENT = " " * 10


def _height_for_lines(lines: int, line_height: int = DEFAULT_LINE_HEIGHT) -> int:
    """「几行字」→ 估算的窗口高度（没有字体上下文时的兜底）。"""
    rows = max(1, int(lines))
    return (TOP_MARGIN + TITLE_HEIGHT + 4 + rows * int(line_height)
            + BOTTOM_MARGIN)


def default_size() -> tuple[int, int]:
    """默认窗口尺寸的估算值（真实尺寸由 `PinBox.default_geometry()` 按字体算）。"""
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


def split_lines(text: str) -> list[str]:
    """一条消息里可能带着换行（并条、外部粘贴）：拆成多行，各占一个时间戳。"""
    return [part.strip() for part in (text or "").splitlines() if part.strip()]


@dataclass
class Row:
    """窗口里的一「条」：一行 ASR 原文 +（可选）跟在它下面的那行译文。"""

    uid: int
    ts: float
    src: str = ""
    dst: str = ""
    kind: str = "normal"        # normal / note / error / live（确定）/ live-dim（还在猜）
    #: 这条是不是「一句 ASR」—— 只有它会被后来的译文配对。错误提示、OCR 结果这种
    #: 普通行不该抢别人的译文。
    pairable: bool = False


@dataclass
class PinStyle:
    """窗口的显示配置（齿轮菜单 + 设置页共用同一份）。

    落盘的是这一整个 dataclass：字体、行高、透明度、时间戳、配色、历史条数，
    以及用户拖出来的窗口尺寸。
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
    """一个可拖动、可缩放的聊天式文本窗。所有写入方法都是线程安全的。"""

    def __init__(self, root: tk.Misc, palette: Palette = DARK, title: str = "扬声器通道",
                 x: int = 16, y: int = 16, lines: int = DEFAULT_LINES,
                 width: int = DEFAULT_WIDTH, opacity: float = 0.92,
                 show_time: bool = True,
                 on_move: Callable[[int, int], None] | None = None,
                 on_close: Callable[[], None] | None = None,
                 style: PinStyle | None = None,
                 on_style_change: Callable[[PinStyle], None] | None = None) -> None:
        self.root = root
        self.palette = palette
        self.title = title
        self.on_move = on_move
        self.on_close = on_close
        self.on_style_change = on_style_change

        self.style = (style.normalized() if style is not None
                      else PinStyle(width=max(MIN_WIDTH, int(width)),
                                    opacity=opacity, show_time=show_time,
                                    ).normalized())
        if self.style.height <= 0:
            # 高度按**实测行高**算十行：字号、DPI、字体回退都会改变一行有多高，
            # 写死 22 px 的话在 150% 缩放的机器上只能看见五六行。
            self.style.height = self._height_for_lines(lines)
        self.width = self.style.width
        self.height = self.style.height

        #: 窗口里的每一条：ASR 行 +（可选）译文行。uid → Row 便于中途给某一条补译文。
        self._rows: list[Row] = []
        self._by_uid: dict[int, Row] = {}
        self._next_uid = 0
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
        self.win.deiconify()
        # 光标回调挂在**每个**子控件上：Tk 只把 <Motion> 发给指针下面的那个控件，
        # 漏掉一个（按钮、滚动条）就会留下「鼠标已经在窗口中间、光标还是 resize」。
        self._bind_pointer()
        self.win.bind("<Configure>", self._on_configure)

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

    def _measure_font(self):
        """量字宽/行高用的字体对象：每 400 ms 建一个太浪费，缓存到样式上。"""
        key = (self.style.font_family, self.style.font_size)
        cached = getattr(self, "_measure", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        from tkinter import font as tkfont

        font = tkfont.Font(family=self.style.font_family, size=self.style.font_size)
        self._measure = (key, font)
        return font

    def _linespace(self) -> int:
        """一行字实际有多高（像素）。字号、DPI、字体回退都会影响它。"""
        try:
            return max(10, int(self._measure_font().metrics("linespace")))
        except Exception:  # noqa: BLE001
            return max(10, int(self.style.font_size) + 6)

    def _height_for_lines(self, lines: int) -> int:
        """「几行字」→ 窗口高度：标题栏 + 上下留白 + n 行实测行高。"""
        rows = max(1, int(lines))
        return (TOP_MARGIN + TITLE_HEIGHT + 4 + rows * self._linespace()
                + BOTTOM_MARGIN)

    def default_geometry(self) -> tuple[int, int]:
        """默认窗口尺寸：宽度沿用 520，高度按当前字体下的十行算。"""
        return DEFAULT_WIDTH, self._height_for_lines(DEFAULT_LINES)

    def _configure_tags(self) -> None:
        view = self._view_palette
        linespace = self._linespace()
        self.text.tag_configure("error", foreground=view.danger)
        self.text.tag_configure("note", foreground=view.text_dim)
        self.text.tag_configure("time", foreground=view.text_dim,
                                font=(self.style.font_family,
                                      max(8, self.style.font_size - 2)))
        # 还在猜的那一半：整行浅色，等它确定了再换回强调色
        self.text.tag_configure("live", foreground=view.accent)
        self.text.tag_configure("live-dim", foreground=view.text_dim)
        # 译文行：强调色，跟原文行区分开
        self.text.tag_configure("dst", foreground=view.accent)
        # 行距只补差值：字体自己的行高已经含了字身，再按「字号」估就会双重计算，
        # 大字号下表现为行与行之间裂开一大截。
        self.text.tag_configure("line", spacing1=0,
                                spacing3=max(0, int(self.style.line_height) - linespace))

    def _layout(self) -> None:
        """按当前宽高摆放所有子控件。

        place 而不是 pack：无边框窗口要自己算坐标，resize 时这些坐标全都要重算，
        pack 那套增量布局在这里反而更难对齐。
        """
        w, h = self.width, self.height
        title_y = TOP_MARGIN
        content_top = TOP_MARGIN + TITLE_HEIGHT + 4
        content_bottom = max(content_top + 16, h - BOTTOM_MARGIN)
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
        except Exception:  # noqa: BLE001
            pass
        self._configure_tags()
        self._apply_alpha()
        self._redraw()
        self._layout()

    # ---------- 几何：拖动 / 缩放 ----------
    def _pointer_local(self) -> tuple[int, int]:
        """指针在窗口内的坐标。

        用 `winfo_pointerx/y` 而不是事件的 `x_root/y_root`：前者和 `winfo_rootx`
        是同一套坐标（Tk 自己换算过），后者在 DPI 缩放下会和窗口坐标差一截，
        于是「边框」的判断范围整体偏移 —— 表现为窗口中间也冒出 resize 光标。
        """
        try:
            return (self.win.winfo_pointerx() - self.win.winfo_rootx(),
                    self.win.winfo_pointery() - self.win.winfo_rooty())
        except Exception:  # noqa: BLE001
            return (-1, -1)

    def _edge_for(self, x: int, y: int) -> str | None:
        """窗口内坐标 → 边（'n'/'s'/'e'/'w' 的组合）；不在边框上返回 None。"""
        if x < 0 or y < 0 or x > self.width or y > self.height:
            return None
        if EDGE < x < self.width - EDGE and EDGE < y < self.height - EDGE:
            return None                     # 中间那一大块永远是箭头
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

    def _edge_at_pointer(self) -> str | None:
        return self._edge_for(*self._pointer_local())

    def _bind_pointer(self) -> None:
        """把 <Motion> / <Leave> 挂到所有子控件上（新控件建好后要再调一次）。"""
        widgets = [self.win, self.title_label, self.text,
                   getattr(self, "scroll", None),
                   getattr(self, "copy_btn", None),
                   getattr(self, "gear_btn", None),
                   getattr(self, "close_label", None)]
        for widget in widgets:
            if widget is None:
                continue
            try:
                widget.bind("<Motion>", self._on_motion, add="+")
                widget.bind("<Leave>", self._on_leave_window, add="+")
            except Exception:  # noqa: BLE001
                pass

    def _set_cursor(self, edge: str | None) -> None:
        """边框上给 resize 光标，其余位置显式恢复箭头。"""
        cursor = self._CURSORS.get(edge or "", "arrow")
        for widget in (self.win, self.title_label, self.text):
            try:
                widget.configure(cursor=cursor)
            except Exception:  # noqa: BLE001
                pass

    _CURSORS: ClassVar[dict[str, str]] = {
        "n": "size_ns", "s": "size_ns",
        "e": "size_we", "w": "size_we",
        "ne": "size_ne_sw", "sw": "size_ne_sw",
        "nw": "size_nw_se", "se": "size_nw_se",
    }

    def _on_motion(self, _event=None) -> None:
        edge = self._edge_at_pointer()
        if edge == self._hover_edge:
            return
        self._hover_edge = edge
        self._set_cursor(edge)

    def _on_leave_window(self, _event=None) -> None:
        self._hover_edge = None
        self._set_cursor(None)

    def _on_configure(self, event) -> None:
        """窗口真实尺寸变了（拖边框 / 系统缩放 / 外部改 geometry）就重排。

        布局一律以事件里的真实宽高为准：`self.width` 只是「最后一次已知」，
        一旦和真实窗口不一致，右上角那几个按钮就会跑到窗口外面去。
        """
        if getattr(event, "widget", None) is not None and event.widget is not self.win:
            return
        try:
            width, height = int(event.width), int(event.height)
        except (TypeError, ValueError):
            return
        if width <= 1 or height <= 1:
            return
        if (width, height) == (self.width, self.height):
            return
        self.width, self.height = width, height
        self.style.width, self.style.height = width, height
        self._layout()
        self._apply_round_region()
        self._keep_bottom()

    def _on_press(self, event) -> None:
        edge = self._edge_at_pointer()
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

    def _close_menu(self) -> None:
        """右键：临时隐藏（设置里仍然是开着的，下次启动还会出现）。"""
        self.hide()

    # ---------- 内容 ----------
    def _post(self, fn) -> None:
        if self._closed:
            return
        try:
            self.root.after(0, fn)
        except Exception:  # noqa: BLE001
            pass                                  # 窗口已经销毁

    def _add_row(self, src: str, dst: str = "", kind: str = "normal",
                 ts: float | None = None, pairable: bool = False) -> Row:
        self._next_uid += 1
        row = Row(uid=self._next_uid,
                  ts=float(ts) if ts is not None else time.time(),
                  src=src, dst=dst, kind=kind, pairable=pairable)
        self._rows.append(row)
        self._by_uid[row.uid] = row
        self._trim_history()
        self._post(lambda uid=row.uid: self._render_row_by_uid(uid))
        return row

    def _trim_history(self) -> None:
        limit = int(self.style.history_limit or 0)
        if limit <= 0 or len(self._rows) <= limit:
            return
        drop = len(self._rows) - limit
        removed, self._rows = self._rows[:drop], self._rows[drop:]
        for row in removed:
            self._by_uid.pop(row.uid, None)
        self._post(self._redraw)          # 前面被切掉了，只能整块重画

    def _mark(self, uid: int) -> tuple[str, str]:
        return f"r{uid}s", f"r{uid}e"

    def _render_row_by_uid(self, uid: int) -> None:
        row = self._by_uid.get(uid)
        if row is not None:
            self._render_row(row)

    def _render_row(self, row: Row) -> None:
        """只重画这一条（ASR 行 + 可能的译文行），其它条目一个字都不动。

        译文是**插在它那一行下面**的：新的一句 ASR 已经出现在下面了，译文回来时
        还得插到上面去，所以每条都留一对 mark 当锚点，而不是「只往末尾追加」。
        """
        if self._closed:
            return
        start, end = self._mark(row.uid)
        try:
            self.text.configure(state="normal")
            names = self.text.mark_names()
            if start in names and end in names:
                at = self.text.index(start)
                self.text.delete(start, end)
                self.text.mark_set("insert", at)
            else:
                self.text.mark_set("insert", "end-1c")
                self.text.mark_set(start, "insert")
                self.text.mark_gravity(start, "left")
                self.text.mark_set(end, "insert")
                # 两个 mark 都用 left gravity：后面再往同一位置追加新行时，
                # 这一条的「末尾」不会被新内容推着往后跑（否则重画上一条会把
                # 下一条一起删掉）。
                self.text.mark_gravity(end, "left")
            self.text.mark_set(start, "insert")
            # 写自己这一块期间，起点必须钉住（left）；写完之后改回 right ——
            # 这样别的条目被重画、正好插在「这个位置」时，本条的起点会跟着往后
            # 让开，而不是把自己指到别人的文字上去。
            self.text.mark_gravity(start, "left")
            self._write_row(row)
            self.text.mark_set(end, "insert")
            self.text.mark_gravity(start, "right")
            self.text.configure(state="disabled")
        except Exception:  # noqa: BLE001
            pass
        self._keep_bottom()

    def _write_row(self, row: Row) -> None:
        prefix = stamp(row.ts) if self.style.show_time else ""
        if prefix:
            self.text.insert("insert", prefix + "  ", "time")
        tag = {"error": "error", "note": "note",
               "live": "live", "live-dim": "live-dim"}.get(row.kind, "line")
        self.text.insert("insert", row.src, tag)
        self.text.insert("insert", chr(10))
        if row.dst:
            if prefix:
                self.text.insert("insert", INDENT, "time")
            self.text.insert("insert", row.dst, "dst")
            self.text.insert("insert", chr(10))

    def _redraw(self) -> None:
        if self._closed:
            return
        try:
            self.text.configure(state="normal")
            for uid in list(self._by_uid):
                start, end = self._mark(uid)
                for name in (start, end):
                    try:
                        self.text.mark_unset(name)
                    except Exception:  # noqa: BLE001
                        pass
            self.text.delete("1.0", "end")
            self.text.configure(state="disabled")
        except Exception:  # noqa: BLE001
            pass
        for row in list(self._rows):
            self._render_row(row)

    def append(self, text: str, meta: dict | None = None, kind: str = "normal") -> None:
        """追加一行普通文本（错误提示、OCR 结果、没有配对对象时的兜底）。

        文本里若带着换行（并条、外部粘贴），拆成多行、共用同一个时间戳。
        """
        ts = (meta or {}).get("ts")
        for part in split_lines(text):
            item = cap_text(part)
            if item:
                self._add_row(item, kind=kind, ts=ts)

    def set_translation(self, text: str, meta: dict | None = None) -> None:
        """给**最早一条还没有译文的 ASR 行**补上译文（挂在它下面）。

        逐句同传是一条一条往外发的，ASR 那边可能已经又长出一两句了，所以译文
        要插到自己那一行下面，而不是直接追加到末尾。
        """
        parts = split_lines(text)
        if not parts:
            return
        untranslated = bool((meta or {}).get("untranslated"))
        for part in parts:
            item = cap_text(part)
            if not item:
                continue
            target = self._next_pairable()
            if target is None:
                self.append(item, meta)       # 没有待配对的 ASR 行：当普通行
                continue
            target.pairable = False           # 这一句的配对机会用掉了
            if untranslated:
                continue                      # 翻译没出来：只留上面那行原文
            target.dst = item
            self._post(lambda uid=target.uid: self._render_row_by_uid(uid))

    def _next_pairable(self) -> Row | None:
        for row in self._rows:
            if row.pairable and not row.dst and row.src:
                return row
        return None

    # ---------- 实时字幕：先占一行，逐步确定 ----------
    @property
    def live_uid(self) -> int | None:
        for row in reversed(self._rows):
            if row.kind in ("live", "live-dim"):
                return row.uid
        return None

    def begin_caption(self, meta: dict | None = None) -> int:
        """当前这一句第一次出声：先在底部占一行（时间戳已经在走了）。"""
        ts = (meta or {}).get("ts")
        row = self._add_row("", kind="live", ts=ts, pairable=True)
        return row.uid

    def update_caption(self, stable: str, tentative: str = "") -> None:
        """滚动重解码的中间结果：只改「当前这一句」那一行。

        稳定部分正常显示，还在猜的一半用浅色；整句都还没稳定时只显示浅色的猜测，
        免得窗口看起来像卡住了。
        """
        uid = self.live_uid
        if uid is None:
            if not (stable or tentative):
                return
            uid = self.begin_caption()
        row = self._by_uid.get(uid)
        if row is None:
            return
        stable = (stable or "").strip()
        tentative = (tentative or "").strip()
        row.src = cap_text(stable or tentative)
        row.kind = "live" if stable else "live-dim"
        self._post(lambda: self._render_row_by_uid(uid))

    def finish_caption(self, text: str | None = None) -> int | None:
        """这一句定稿：那一行从「正在确定」变成正式字幕，留在历史里等译文。

        返回被定稿的 uid（没有译文时它一直占着「最早待配对」那个位置）。
        """
        uid = self.live_uid
        if uid is None:
            return None
        row = self._by_uid.get(uid)
        if row is None:
            return None
        final = (text or "").strip()
        if final:
            row.src = cap_text(final)
        row.kind = "normal"
        if not row.src:
            self.drop_caption(uid)
            return None
        self._post(lambda: self._render_row_by_uid(uid))
        return uid

    def drop_caption(self, uid: int | None = None) -> None:
        """扔掉这一条（定稿出来是空的、或者通道停了）。"""
        target = uid if uid is not None else self.live_uid
        if target is None:
            return
        row = self._by_uid.pop(target, None)
        if row is not None and row in self._rows:
            self._rows.remove(row)
        self._post(lambda: self._drop_row_text(target))

    def _drop_row_text(self, uid: int) -> None:
        start, end = self._mark(uid)
        try:
            self.text.configure(state="normal")
            names = self.text.mark_names()
            if start in names and end in names:
                self.text.delete(start, end)
            for name in (start, end):
                try:
                    self.text.mark_unset(name)
                except Exception:  # noqa: BLE001
                    pass
            self.text.configure(state="disabled")
        except Exception:  # noqa: BLE001
            pass

    def set_status(self, text: str) -> None:
        if self._closed:
            return
        try:
            self.root.after(0, lambda: self.title_label.configure(
                text=f"{self.title} · {text}"))
        except Exception:  # noqa: BLE001
            pass

    # ---------- 滚动 ----------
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

    # ---------- 复制 / 清理 ----------
    def copy_all(self) -> bool:
        """把窗口里现有的内容整块写进剪贴板。空窗口什么都不做。

        时间戳跟着一起拷，译文比原文缩进一格：粘出去以后还是「一问一答」的样子。
        """
        rows: list[str] = []
        for row in self._rows:
            prefix = stamp(row.ts) if self.style.show_time else ""
            head = f"{prefix}  {row.src}" if prefix else row.src
            if row.src:
                rows.append(head)
            if row.dst:
                rows.append(f"{INDENT}{row.dst}" if prefix else f"  {row.dst}")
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
        """原文行（按显示顺序，最旧在最上面）。"""
        return [row.src for row in self._rows if row.src]

    @property
    def rows(self) -> list[Row]:
        return list(self._rows)

    def clear(self) -> None:
        """清空历史与未定稿的那一行。× 关窗时也走这里。"""
        self._rows = []
        self._by_uid = {}
        self._next_uid = 0
        if not self._closed:
            self._post(self._redraw)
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
