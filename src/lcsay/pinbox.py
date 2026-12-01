"""屏幕上的字幕小窗：扬声器通道的聊天流，以及图像识别的一次性结果窗。

与底部悬浮条（`overlay.OverlayBar`）的分工：

- 底部悬浮条服务**麦克风**：边说边出字 + 电平条。
- 这个窗口服务**扬声器通道**：一句一组往下追加 —— 上面一行原文，下面缩进一行
  译文。当前这一句先以「还在听」的样子出现在最下面（浅色 + 光标），静音达标
  那一刻定格为正式原文，译文回来之后**按原句**挂到它下面。翻译慢一点也不挡
  ASR，下一句照常往下长。
- 图像识别复用同一个窗口，但开成 `stateless=True`：没有时间戳、没有历史条数，
  每次框选都是一个全新的窗口，复制出来也是干干净净的原文 / 译文。

历史是**无限**的（实际封顶 `HARD_HISTORY_CAP` 条，防止挂一整晚越来越卡）：
新句贴着底部出现，往上翻用滚轮或右侧细滚动条；用户正在往上翻的时候，新内容
不会把视口拽回底部。× 关窗时历史一起丢掉 —— 它只表示「刚才那几句」。

窗口本身：无边框圆角卡片、半透明、置顶、不抢焦点；整块可拖动（拖完把坐标存回
设置）；四边四角可缩放（被拖的那条边跟着鼠标走，对边不动）；右上角的齿轮 /
复制 / 关闭三个按钮只在鼠标进入窗口时出现。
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
from .theme import (
    BASE_FONT,
    DARK,
    LIGHT,
    IconButton,
    Palette,
    RoundButton,
    ToggleSwitch,
    _blend,
    round_rect,
)

log = logging.getLogger("pinbox")

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

#: 卡片底色与描边。不跟主界面同色：主界面是近黑的深灰，字幕窗用略亮的石板蓝，
#: 叠在游戏 / 视频上一眼能分清「这是字幕」；浅色同理。
SURFACE = {"dark": "#1c2530", "light": "#f8fafc"}
OUTLINE = {"dark": "#34414f", "light": "#d3dce6"}

DEFAULT_WIDTH = 520
DEFAULT_LINE_HEIGHT = 26
DEFAULT_LINES = 10            # 默认十行字：一屏能同时看见提问和回答
FONT_FAMILY = BASE_FONT       # 与主界面同一套字体（随包的 Noto Sans SC）

RADIUS = 12                   # 卡片圆角
#: 圆角靠「透明色键」实现：窗口底色设成这个几乎不会出现的颜色，卡片画在画布上，
#: 四个角露出来的色键像素由系统抠掉。不用 SetWindowRgn —— 窗口带透明度（分层
#: 窗口）时设了区域，缩放后新露出来的部分不重画：拉宽一片黑、上下拉文字重影。
CORNER_KEY = "#010203"
PAD = 14                      # 卡片内边距
HEADER_H = 40                 # 标题栏高度
GAP = 6                       # 标题栏与文字区之间
GROUP_GAP = 7                 # 两组（原文 + 译文）之间多留的空隙
MIN_WIDTH = 280
MIN_HEIGHT = 120
EDGE = 6                      # 边框缩放的抓取宽度（px）
BTN = 24                      # 标题栏图标按钮尺寸
TITLE_SIZE = 12               # 标题字号
STATUS_SIZE = 10              # 标题后面那句状态的字号
HARD_HISTORY_CAP = 2000       # 「无限历史」的实际上限

#: 保留旧名字：外部代码 / 测试里可能还在引用
TITLE_HEIGHT = HEADER_H


def _height_for_lines(lines: int, line_height: int = DEFAULT_LINE_HEIGHT) -> int:
    """「几行字」→ 估算的窗口高度（没有字体上下文时的兜底）。"""
    rows = max(1, int(lines))
    return HEADER_H + GAP + rows * int(line_height) + PAD


def default_size() -> tuple[int, int]:
    """默认窗口尺寸的估算值（真实尺寸由 `PinBox.default_geometry()` 按字体算）。"""
    return DEFAULT_WIDTH, _height_for_lines(DEFAULT_LINES)


def stamp(ts: float | int | None) -> str:
    """时间戳 → HH:MM:SS。拿不到就返回空串（宁可不显示，也不要写个 — 进去）。"""
    if ts is None:
        return ""
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return ""


def cap_text(text: str, limit: int = 220) -> str:
    """单条字幕的字符上限：再长就不是一句话了，窗口也装不下。"""
    item = (text or "").strip()
    if limit > 0 and len(item) > limit:
        return item[: limit - 1] + "…"
    return item


def split_lines(text: str) -> list[str]:
    """一条消息里可能带着换行（外部粘贴、OCR 多行）：拆成多行，各占一条。"""
    return [part.strip() for part in (text or "").splitlines() if part.strip()]


def resize_rect(edge: str, rect: tuple[int, int, int, int], dx: int, dy: int,
                min_w: int = MIN_WIDTH, min_h: int = MIN_HEIGHT,
                ) -> tuple[int, int, int, int]:
    """拖边框缩放：起始矩形 (x, y, w, h) + 指针位移 → 新矩形。

    规则只有一条：**被拖的那条边跟着鼠标走，对边不动**。所以拖左边 / 上边时，
    宽高变了，窗口的 x / y 也要一起挪；触到最小尺寸就停在那里，对边仍然不动。
    """
    x, y, w, h = rect
    nx, ny, nw, nh = x, y, w, h
    if "e" in edge:
        nw = max(min_w, w + dx)
    if "w" in edge:
        nw = max(min_w, w - dx)
        nx = x + w - nw
    if "s" in edge:
        nh = max(min_h, h + dy)
    if "n" in edge:
        nh = max(min_h, h - dy)
        ny = y + h - nh
    return nx, ny, nw, nh


@dataclass
class Row:
    """窗口里的一「条」：一行原文 +（可选）跟在它下面的那行译文。"""

    uid: int
    ts: float
    src: str = ""
    dst: str = ""
    kind: str = "normal"        # normal / note / error / live（确定）/ live-dim（还在猜）
    #: 这条是不是在等译文 —— 只有它会被后来的译文配对。错误提示这种普通行
    #: 不该抢别人的译文。
    pairable: bool = False
    #: 配对用的原句（未截断）。译文按它找自己的那一行，找不到才按先后顺序兜底。
    key: str = ""


@dataclass
class PinStyle:
    """窗口的显示配置（齿轮面板 + 设置页共用同一份）。

    落盘的是这一整个 dataclass：字体、行高、透明度、时间戳、配色、历史条数，
    以及用户拖出来的窗口尺寸。
    """

    font_family: str = FONT_FAMILY
    font_size: int = 13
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
        size = max(8, min(32, int(self.font_size or 13)))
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


def draw_card(c: tk.Canvas, w: int, h: int, r: int, fill: str, outline: str) -> None:
    """圆角卡片：四个扇形 + 两个矩形填底，四段圆弧 + 四条直线描边。

    不用平滑多边形：Tk 的 smooth 样条在 Windows 上算出来的圆角只有两三个像素，
    看起来像被切掉一个角。这里的圆角是精确的 r 像素；角外面是窗口的色键，
    会被系统整块抠掉，所以不会留下任何黑色像素。
    """
    x1, y1 = w - 1, h - 1
    d = 2 * r
    corners = ((0, 0, d, d, 90), (x1 - d, 0, x1, d, 0),
               (0, y1 - d, d, y1, 180), (x1 - d, y1 - d, x1, y1, 270))
    c.create_rectangle(r, 0, x1 - r, y1, fill=fill, outline="")
    c.create_rectangle(0, r, x1, y1 - r, fill=fill, outline="")
    for a, b, cx, cy, start in corners:
        c.create_arc(a, b, cx, cy, start=start, extent=90, style="pieslice",
                     fill=fill, outline=fill)
    for a, b, cx, cy, start in corners:
        c.create_arc(a, b, cx, cy, start=start, extent=90, style="arc",
                     outline=outline, width=1)
    c.create_line(r, 0, x1 - r + 1, 0, fill=outline)
    c.create_line(r, y1, x1 - r + 1, y1, fill=outline)
    c.create_line(0, r, 0, y1 - r + 1, fill=outline)
    c.create_line(x1, r, x1, y1 - r + 1, fill=outline)


# ---------------------------------------------------------------- 小控件
class _ThinScrollbar(tk.Canvas):
    """细圆角滚动条：轨道透明，只画一根滑块。

    `tk.Scrollbar` 在 Windows 上会无视 bg / troughcolor，画出来永远是一根原生
    灰条，叠在深色卡片上非常扎眼。这里自己画：内容不满一屏时什么都不画；
    滚动或鼠标在窗口里时显示，静置一会儿自动隐去；悬停 / 拖动时加粗提亮。
    接口与 Tk 的 yscrollcommand 对齐：`set(first, last)`。
    """

    IDLE_MS = 1400

    def __init__(self, parent, view: Callable, bg: str, color: str, hot: str,
                 width: int = 8) -> None:
        super().__init__(parent, width=width, bd=0, highlightthickness=0, bg=bg,
                         cursor="arrow")
        self._view = view                 # text.yview
        self._color = color
        self._hot = hot
        self._first, self._last = 0.0, 1.0
        self._hover = False
        self._drag: tuple[int, float] | None = None
        self._awake = False
        self._sleep_job: str | None = None
        self.enabled = True
        #: 外部（窗口）告诉它「鼠标在窗口里」：这时一直显示
        self.pinned = False
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.bind("<Button-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Configure>", lambda _e: self._draw())

    def recolor(self, bg: str, color: str, hot: str) -> None:
        self._color, self._hot = color, hot
        self.configure(bg=bg)
        self._draw()

    # ---------- 与 Text 的约定 ----------
    def set(self, first, last) -> None:
        try:
            first, last = float(first), float(last)
        except (TypeError, ValueError):
            return
        changed = (abs(first - self._first) > 1e-6 or abs(last - self._last) > 1e-6)
        self._first, self._last = first, last
        if changed:
            self.wake()
        self._draw()

    @property
    def overflow(self) -> bool:
        return (self._last - self._first) < 0.999

    def wake(self) -> None:
        """有滚动发生：亮起来，过一会儿再自己隐去。"""
        self._awake = True
        if self._sleep_job is not None:
            try:
                self.after_cancel(self._sleep_job)
            except Exception:  # noqa: BLE001
                pass
        try:
            self._sleep_job = self.after(self.IDLE_MS, self._sleep)
        except Exception:  # noqa: BLE001
            self._sleep_job = None
        self._draw()

    def _sleep(self) -> None:
        self._sleep_job = None
        self._awake = False
        self._draw()

    def _set_hover(self, hover: bool) -> None:
        self._hover = hover
        self._draw()

    def _thumb(self) -> tuple[float, float]:
        h = max(1, self.winfo_height())
        top = self._first * h
        bottom = max(top + 24, self._last * h)
        if bottom > h:
            top, bottom = max(0.0, h - (bottom - top)), h
        return top, bottom

    def _draw(self) -> None:
        self.delete("all")
        if not self.enabled or not self.overflow:
            return
        visible = self._awake or self.pinned or self._hover or self._drag is not None
        if not visible:
            return
        w = max(1, self.winfo_width())
        hot = self._hover or self._drag is not None
        bar = 6 if hot else 4
        x0 = (w - bar) / 2
        top, bottom = self._thumb()
        color = self._hot if hot else self._color
        round_rect(self, x0, top + 1, x0 + bar, bottom - 1, bar / 2,
                   fill=color, outline=color)

    # ---------- 交互 ----------
    def _on_press(self, event) -> str:
        top, bottom = self._thumb()
        if top <= event.y <= bottom:
            self._drag = (event.y, self._first)
        else:
            try:
                self._view("scroll", -1 if event.y < top else 1, "pages")
            except Exception:  # noqa: BLE001
                pass
        self._draw()
        return "break"

    def _on_drag(self, event) -> str:
        if self._drag is None:
            return "break"
        start_y, start_first = self._drag
        h = max(1, self.winfo_height())
        target = start_first + (event.y - start_y) / h
        try:
            self._view("moveto", max(0.0, min(1.0, target)))
        except Exception:  # noqa: BLE001
            pass
        return "break"

    def _on_release(self, _event) -> str:
        self._drag = None
        self.wake()
        return "break"


class _Stepper(tk.Frame):
    """「−  数值  +」小步进器。比 Spinbox 好看，也不需要键盘焦点。"""

    def __init__(self, parent, value: int, lo: int, hi: int, step: int,
                 view: Palette, bg: str, field: str, font: tuple,
                 on_change: Callable[[int], None],
                 fmt: Callable[[int], str] | None = None) -> None:
        super().__init__(parent, bg=bg)
        self._value = int(value)
        self._lo, self._hi, self._step = int(lo), int(hi), int(step)
        self._on_change = on_change
        self._fmt = fmt or (lambda v: str(v))
        self._view = view
        self._field = field
        box = tk.Frame(self, bg=field)
        box.pack()
        self._minus = self._button(box, "−", -1, font)
        # 宽度按最长的那种写法算（「无限」翻成 Unlimited 时不能被截断）
        chars = max(len(self._fmt(v)) for v in (self._lo, self._hi, self._value))
        self._label = tk.Label(box, text=self._fmt(self._value), bg=field, fg=view.text,
                               font=font, width=max(4, chars + 1), pady=3)
        self._minus.pack(side="left")
        self._label.pack(side="left")
        self._plus = self._button(box, "+", 1, font)
        self._plus.pack(side="left")
        self._refresh()

    def _button(self, parent, text: str, direction: int, font: tuple) -> tk.Label:
        view = self._view
        label = tk.Label(parent, text=text, bg=self._field, fg=view.text_dim,
                         font=(font[0], font[1] + 1, "bold"), width=2, pady=1,
                         cursor="hand2")
        label.bind("<Button-1>", lambda _e: self._bump(direction))
        label.bind("<Enter>", lambda _e: label.configure(fg=view.accent))
        label.bind("<Leave>", lambda _e: label.configure(fg=view.text_dim))
        return label

    def _bump(self, direction: int) -> None:
        value = max(self._lo, min(self._hi, self._value + direction * self._step))
        if value == self._value:
            return
        self.set(value)
        self._on_change(value)

    def set(self, value: int) -> None:
        self._value = max(self._lo, min(self._hi, int(value)))
        self._refresh()

    def get(self) -> int:
        return self._value

    def _refresh(self) -> None:
        self._label.configure(text=self._fmt(self._value))


class _Slider(tk.Canvas):
    """细轨道 + 圆形滑块，拖动或点击设值。"""

    def __init__(self, parent, value: float, lo: float, hi: float, view: Palette,
                 bg: str, on_change: Callable[[float], None], width: int = 150) -> None:
        super().__init__(parent, width=width, height=20, bg=bg, bd=0,
                         highlightthickness=0, cursor="hand2")
        self._value = float(value)
        self._lo, self._hi = float(lo), float(hi)
        self._view = view
        self._on_change = on_change
        self.bind("<Button-1>", self._on_pointer)
        self.bind("<B1-Motion>", self._on_pointer)
        self.bind("<Configure>", lambda _e: self._draw())
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        w = max(20, self.winfo_width() if self.winfo_width() > 1 else int(self["width"]))
        r = 7
        cy = 10
        x0, x1 = r, w - r
        ratio = (self._value - self._lo) / max(1e-6, self._hi - self._lo)
        cx = x0 + (x1 - x0) * max(0.0, min(1.0, ratio))
        track = _blend(self["bg"], self._view.text, 0.18)
        round_rect(self, x0, cy - 2, x1, cy + 2, 2, fill=track, outline=track)
        round_rect(self, x0, cy - 2, cx, cy + 2, 2, fill=self._view.accent,
                   outline=self._view.accent)
        self.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#ffffff",
                         outline=self._view.accent, width=2)

    def _on_pointer(self, event) -> None:
        w = max(20, self.winfo_width())
        r = 7
        ratio = (event.x - r) / max(1, w - 2 * r)
        value = self._lo + (self._hi - self._lo) * max(0.0, min(1.0, ratio))
        value = round(value / 0.02) * 0.02
        if abs(value - self._value) < 1e-6:
            return
        self._value = value
        self._draw()
        self._on_change(value)

    def set(self, value: float) -> None:
        self._value = float(value)
        self._draw()

    def get(self) -> float:
        return self._value


# ---------------------------------------------------------------- 窗口
class PinBox:
    """一个可拖动、可缩放的聊天式字幕窗。

    写入方法（append / set_translation / *_caption / clear）应在 Tk 主线程调用；
    真正的绘制统一经 `root.after(0, ...)` 排队，所以连续写入不会互相打断。
    """

    def __init__(self, root: tk.Misc, palette: Palette = DARK, title: str = "扬声器通道",
                 x: int = 16, y: int = 16, lines: int = DEFAULT_LINES,
                 width: int = DEFAULT_WIDTH, opacity: float = 0.92,
                 show_time: bool = True,
                 on_move: Callable[[int, int], None] | None = None,
                 on_close: Callable[[], None] | None = None,
                 style: PinStyle | None = None,
                 on_style_change: Callable[[PinStyle], None] | None = None,
                 stateless: bool = False,
                 placeholder: str | None = None) -> None:
        self.root = root
        self.palette = palette
        self.title = title
        self.on_move = on_move
        self.on_close = on_close
        self.on_style_change = on_style_change
        #: 一次性窗口（图像识别）：没有时间戳、没有历史设置、不落盘样式
        self.stateless = bool(stateless)
        self.placeholder = placeholder if placeholder is not None else tr("等待声音…")

        self.style = (style.normalized() if style is not None
                      else PinStyle(width=max(MIN_WIDTH, int(width)),
                                    opacity=opacity, show_time=show_time,
                                    ).normalized())
        if self.stateless:
            self.style.show_time = False
            self.style.history_limit = 0
        if self.style.height <= 0:
            # 高度按**实测行高**算：字号、DPI、字体回退都会改变一行有多高，
            # 写死 22 px 的话在 150% 缩放的机器上只能看见五六行。
            self.style.height = self._height_for_lines(lines)
        self.width = self.style.width
        self.height = self.style.height

        #: 窗口里的每一条：原文行 +（可选）译文行。uid → Row 便于中途给某一条补译文。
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
        self._status = ""
        self._tone = ""
        self._hovering = False
        self._hover_job: str | None = None
        self._layout_job: str | None = None
        self._fit_job: str | None = None
        #: 一次性窗口按内容自动长高；用户自己拖过边框就不再自作主张
        self._autofit = self.stateless

        bg = self._bg
        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self._apply_alpha()
        self.win.configure(bg=CORNER_KEY)
        try:
            self.win.attributes("-transparentcolor", CORNER_KEY)
        except Exception:  # noqa: BLE001
            pass
        self.win.geometry(f"{self.width}x{self.height}+{int(x)}+{int(y)}")

        # 背景画布：卡片描边、状态圆点、标题、分隔线都画在这上面
        self.canvas = tk.Canvas(self.win, bg=CORNER_KEY, bd=0, highlightthickness=0)
        self.canvas.place(x=0, y=0, relwidth=1, relheight=1)

        self.text = tk.Text(
            self.win, bg=bg, fg=self._view_palette.text, bd=0,
            highlightthickness=0, wrap="word", cursor="arrow",
            font=self._font(), padx=0, pady=0, spacing1=0, spacing3=0,
            selectbackground=bg, inactiveselectbackground=bg,
            selectforeground=self._view_palette.text)
        self.text.configure(state="disabled")
        self.scroll = _ThinScrollbar(self.win, self.text.yview, bg=bg,
                                     color=self._thumb_color, hot=self._thumb_hot)
        self.scroll.enabled = self.style.show_scrollbar
        self.text.configure(yscrollcommand=self._on_yview)

        self.empty_label = tk.Label(
            self.win, text=self.placeholder, bg=bg, fg=self._faint,
            font=(self.style.font_family, max(9, self.style.font_size - 1)))

        view = self._view_palette
        self.gear_btn = IconButton(self.win, "gear", self.open_style_menu, view,
                                   size=BTN, bg=bg, tooltip=tr("窗口显示设置"))
        self.copy_btn = IconButton(self.win, "copy", self.copy_all, view,
                                   size=BTN, bg=bg, tooltip=tr("复制窗口内容"))
        self.close_btn = IconButton(self.win, "close", self.close, view,
                                    size=BTN, bg=bg, tooltip=tr("关闭"))

        for widget in (self.win, self.canvas, self.text, self.empty_label):
            widget.bind("<Button-1>", self._on_press)
            widget.bind("<B1-Motion>", self._on_drag)
            widget.bind("<ButtonRelease-1>", self._on_release)
            widget.bind("<MouseWheel>", self._on_wheel)

        self._configure_tags()
        self._layout()
        self._draw_chrome()
        self._toolwindow()
        self.win.deiconify()
        # 光标回调挂在**每个**子控件上：Tk 只把 <Motion> 发给指针下面的那个控件，
        # 漏掉一个（按钮、滚动条）就会留下「鼠标已经在窗口中间、光标还是 resize」。
        self._bind_pointer()
        self.win.bind("<Configure>", self._on_configure)
        self._refresh_empty()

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
        return SURFACE.get(view.name, view.surface)

    @property
    def _outline(self) -> str:
        view = self._view_palette
        return OUTLINE.get(view.name, view.border)

    @property
    def _faint(self) -> str:
        """比 text_dim 再淡一档：占位文字、还在猜的字。"""
        return _blend(self._view_palette.text_dim, self._bg, 0.35)

    @property
    def _thumb_color(self) -> str:
        return _blend(self._bg, self._view_palette.text, 0.28)

    @property
    def _thumb_hot(self) -> str:
        return _blend(self._bg, self._view_palette.text, 0.50)

    def _apply_alpha(self) -> None:
        try:
            self.win.attributes("-alpha", self.style.opacity)
        except Exception:  # noqa: BLE001
            pass

    def _font(self, delta: int = 0, *extra: str) -> tuple:
        return (self.style.font_family, max(7, self.style.font_size + delta), *extra)

    def _measure_font(self):
        """量字宽/行高用的字体对象：缓存到样式上，别每次都建。"""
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
        """「几行字」→ 窗口高度：标题栏 + 留白 + n 行实测行高。"""
        rows = max(1, int(lines))
        return HEADER_H + GAP + rows * self._linespace() + PAD

    def default_geometry(self) -> tuple[int, int]:
        """默认窗口尺寸：宽度沿用 520，高度按当前字体下的十行算。"""
        return DEFAULT_WIDTH, self._height_for_lines(DEFAULT_LINES)

    def _stamp_indent(self) -> int:
        """时间戳那一列有多宽：原文换行、译文都要对齐到它后面。"""
        if not self.style.show_time:
            return 0
        try:
            from tkinter import font as tkfont

            font = tkfont.Font(family=self.style.font_family,
                               size=max(8, self.style.font_size - 2))
            return int(font.measure("00:00:00")) + 10
        except Exception:  # noqa: BLE001
            return 70

    def _configure_tags(self) -> None:
        view = self._view_palette
        linespace = self._linespace()
        extra = max(0, int(self.style.line_height) - linespace)
        indent = self._stamp_indent()
        dst_indent = indent if indent else 14
        try:
            # 时间戳后面是一个 tab：对齐到固定列，原文换行后也接得上
            self.text.configure(tabs=(indent,) if indent else "")
        except Exception:  # noqa: BLE001
            pass
        self.text.tag_configure("time", foreground=self._faint,
                                font=self._font(-2), spacing1=GROUP_GAP)
        # 原文：正常字色；换行后与时间戳后面的位置对齐
        # 原文：正常字色；换行后与时间戳后面的位置对齐。
        # 还在听的那一句浅色，整句都还在猜时更浅；提示 / 错误小一号。
        for name, color, font in (
                ("src", view.text, None),
                ("live", view.text_dim, None),
                ("live-dim", self._faint, None),
                ("note", view.text_dim, self._font(-1)),
                ("error", view.danger, self._font(-1))):
            options: dict = {"foreground": color, "spacing1": GROUP_GAP,
                             "spacing3": extra, "lmargin2": indent}
            if font is not None:
                options["font"] = font
            self.text.tag_configure(name, options)
        self.text.tag_configure("caret", foreground=view.accent)
        # 译文：强调色，整体缩进到原文下面，紧贴着它（不再加组间距）
        self.text.tag_configure("dst", foreground=view.accent, spacing1=2,
                                spacing3=extra, lmargin1=dst_indent,
                                lmargin2=dst_indent)
        # 时间戳那一列的 spacing1 只在时间戳打头时生效，
        # 让第一行也跟后面一样留出组间距会把窗口顶部挤出一条缝：第一行不留
        self.text.tag_configure("first", spacing1=0)
        self.text.tag_raise("first")

    def _layout(self) -> None:
        """按当前宽高摆放所有子控件（place：无边框窗口要自己算坐标）。"""
        w, h = self.width, self.height
        top = HEADER_H + GAP
        bottom = max(top + 16, h - PAD + 4)
        self.text.place(x=PAD, y=top, width=max(40, w - 2 * PAD), height=bottom - top)
        self.scroll.place(x=w - PAD + 2, y=top, width=8, height=bottom - top)
        self._refresh_empty()
        by = (HEADER_H - BTN) // 2 + 1
        self._btn_slots = {
            "close": (w - PAD - BTN + 4, by),
            "copy": (w - PAD - 2 * BTN, by),
            "gear": (w - PAD - 3 * BTN - 4, by),
        }
        self._place_buttons()

    def _place_buttons(self) -> None:
        """三个按钮只在鼠标进入窗口（或齿轮面板开着）时出现。"""
        show = self._hovering or self._style_win is not None
        buttons = {"close": self.close_btn, "copy": self.copy_btn, "gear": self.gear_btn}
        for name, btn in buttons.items():
            try:
                if show:
                    x, y = self._btn_slots[name]
                    btn.place(x=x, y=y)
                    tk.Misc.tkraise(btn)  # Canvas.lift 被重载成了「抬画布项」
                else:
                    btn.place_forget()
            except Exception:  # noqa: BLE001
                pass

    def _draw_chrome(self) -> None:
        """卡片描边 + 状态圆点 + 标题 + 分隔线。"""
        c = self.canvas
        view = self._view_palette
        w, h = self.width, self.height
        try:
            c.delete("all")
            draw_card(c, w, h, RADIUS, self._bg, self._outline)
            x = PAD
            cy = HEADER_H // 2 + 1
            if self._tone:
                color = {"ok": view.ok, "error": view.danger,
                         "busy": view.accent}.get(self._tone, view.text_dim)
                c.create_oval(x, cy - 5, x + 10, cy + 5, fill=color, outline="")
                x += 18
            c.create_text(x, cy, anchor="w", text=self.title, fill=view.text,
                          font=(self.style.font_family, TITLE_SIZE, "bold"))
            if self._status:
                from tkinter import font as tkfont

                try:
                    title_w = tkfont.Font(family=self.style.font_family, size=TITLE_SIZE,
                                          weight="bold").measure(self.title)
                except Exception:  # noqa: BLE001
                    title_w = len(self.title) * 12
                c.create_text(x + title_w + 8, cy, anchor="w", text=self._status,
                              fill=view.text_dim,
                              font=(self.style.font_family, STATUS_SIZE))
            line = _blend(self._bg, self._outline, 0.7)
            c.create_line(PAD, HEADER_H, w - PAD, HEADER_H, fill=line)
        except Exception:  # noqa: BLE001
            pass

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
            if self.stateless:
                self.style.show_time = False
                self.style.history_limit = 0
        if self._closed:
            return
        bg = self._bg
        view = self._view_palette
        try:
            self.win.configure(bg=CORNER_KEY)
            self.canvas.configure(bg=CORNER_KEY)
            self.text.configure(bg=bg, fg=view.text, font=self._font(),
                                selectbackground=bg, inactiveselectbackground=bg,
                                selectforeground=view.text)
            self.scroll.recolor(bg, self._thumb_color, self._thumb_hot)
            self.scroll.enabled = self.style.show_scrollbar
            self.empty_label.configure(bg=bg, fg=self._faint,
                                       font=self._font(-1))
            for btn in (self.gear_btn, self.copy_btn, self.close_btn):
                btn.set_palette(view, bg)
        except Exception:  # noqa: BLE001
            pass
        self._configure_tags()
        self._apply_alpha()
        self._redraw()
        self._layout()
        self._draw_chrome()
        self._trim_history()

    # ---------- 几何：拖动 / 缩放 ----------
    def _pointer_root(self) -> tuple[int, int]:
        """指针的屏幕坐标，与 `winfo_rootx/x` 同一套（Tk 自己换算过）。

        事件里的 `x_root/y_root` 在 DPI 缩放下会和窗口坐标差一截：拖动和缩放
        全都用这一套，否则「拖左边框」会算出一个错位的矩形。
        """
        try:
            return self.win.winfo_pointerx(), self.win.winfo_pointery()
        except Exception:  # noqa: BLE001
            return (0, 0)

    def _pointer_local(self) -> tuple[int, int]:
        """指针在窗口内的坐标。"""
        try:
            px, py = self._pointer_root()
            return px - self.win.winfo_rootx(), py - self.win.winfo_rooty()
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
        """把 <Motion> / <Leave> 挂到所有子控件上。"""
        widgets = [self.win, self.canvas, self.text, self.scroll, self.empty_label,
                   self.copy_btn, self.gear_btn, self.close_btn]
        for widget in widgets:
            try:
                widget.bind("<Motion>", self._on_motion, add="+")
                widget.bind("<Leave>", self._on_leave_window, add="+")
                widget.bind("<Enter>", lambda _e: self._set_hovering(True), add="+")
            except Exception:  # noqa: BLE001
                pass
        try:
            self.scroll.bind("<MouseWheel>", self._on_wheel, add="+")
        except Exception:  # noqa: BLE001
            pass

    def _set_cursor(self, edge: str | None) -> None:
        """边框上给 resize 光标，其余位置显式恢复箭头。"""
        cursor = self._CURSORS.get(edge or "", "arrow")
        for widget in (self.win, self.canvas, self.text, self.empty_label):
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
        self._set_hovering(True)
        if self._resize is not None:
            return
        edge = self._edge_at_pointer()
        if edge == self._hover_edge:
            return
        self._hover_edge = edge
        self._set_cursor(edge)

    def _on_leave_window(self, _event=None) -> None:
        if self._resize is not None:
            return
        self._hover_edge = None
        self._set_cursor(None)
        self._schedule_hover_check()

    # ----- 悬停：按钮与滚动条只在鼠标在窗口里时出现 -----
    def _pointer_inside(self) -> bool:
        try:
            x, y = self._pointer_local()
            return 0 <= x < self.width and 0 <= y < self.height
        except Exception:  # noqa: BLE001
            return False

    def _set_hovering(self, on: bool) -> None:
        if self._closed or on == self._hovering:
            if on:
                self._schedule_hover_check()
            return
        self._hovering = on
        self.scroll.pinned = on
        self.scroll._draw()
        self._place_buttons()
        if on:
            self._schedule_hover_check()

    def _schedule_hover_check(self) -> None:
        """<Leave> 在子控件之间移动时也会触发，所以离开与否靠轮询指针来判断。"""
        if self._hover_job is not None or self._closed:
            return
        try:
            self._hover_job = self.win.after(350, self._hover_check)
        except Exception:  # noqa: BLE001
            self._hover_job = None

    def _hover_check(self) -> None:
        self._hover_job = None
        if self._closed:
            return
        if self._pointer_inside() or self._drag is not None or self._resize is not None:
            self._schedule_hover_check()
            return
        self._set_hovering(False)

    def _on_configure(self, event) -> None:
        """窗口真实尺寸变了（拖边框 / 系统缩放 / 外部改 geometry）就重排。"""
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
        self._relayout()

    def _relayout(self) -> None:
        self._layout()
        self._draw_chrome()
        self._keep_bottom()
        self._repaint()
        self._place_style_menu()

    def _repaint(self) -> None:
        """强制整窗（含所有子窗口）重画一遍。

        窗口带透明度（分层窗口）又设了圆角区域：缩放后 Windows 不会替新露出来的
        那一块发 WM_PAINT，表现为拉大的部分一片黑、上下拉时文字留下重影。
        """
        try:
            user32 = ctypes.windll.user32
            flags = 0x0001 | 0x0004 | 0x0080 | 0x0100   # INVALIDATE|ERASE|ALLCHILDREN|UPDATENOW
            user32.RedrawWindow(self._toplevel_hwnd(), None, None, flags)
        except Exception:  # noqa: BLE001
            pass

    def _schedule_relayout(self) -> None:
        """缩放拖动时每个像素都会来一次：合并到空闲时只重排一次。"""
        if self._layout_job is not None:
            return

        def run() -> None:
            self._layout_job = None
            if not self._closed:
                self._relayout()

        try:
            self._layout_job = self.win.after_idle(run)
        except Exception:  # noqa: BLE001
            self._layout_job = None
            run()

    def _on_press(self, _event=None) -> None:
        px, py = self._pointer_root()
        edge = self._edge_at_pointer()
        if edge:
            self._resize = {"edge": edge, "px": px, "py": py,
                            "rect": (self.win.winfo_x(), self.win.winfo_y(),
                                     self.width, self.height)}
            self._drag = None
            return
        self._drag = (px - self.win.winfo_x(), py - self.win.winfo_y())

    def _on_drag(self, _event=None) -> None:
        if self._resize is not None:
            self._resize_to()
            return
        if self._drag is None:
            return
        px, py = self._pointer_root()
        nx, ny = px - self._drag[0], py - self._drag[1]
        try:
            self.win.geometry(f"+{nx}+{ny}")
        except Exception:  # noqa: BLE001
            pass
        self._place_style_menu(nx, ny)        # 设置面板跟着窗口一起走

    def _resize_to(self, _event=None) -> None:
        r = self._resize
        if r is None:
            return
        px, py = self._pointer_root()
        x, y, w, h = resize_rect(r["edge"], r["rect"], px - r["px"], py - r["py"])
        if (w, h) == (self.width, self.height) and (x, y) == (self.win.winfo_x(),
                                                              self.win.winfo_y()):
            return
        self.width, self.height = w, h
        self.style.width, self.style.height = w, h
        try:
            self.win.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:  # noqa: BLE001
            return
        self._schedule_relayout()

    def apply_geometry(self, width: int, height: int,
                       x: int | None = None, y: int | None = None) -> None:
        """改窗口尺寸（可选同时改位置），并重算布局与圆角区域。"""
        width = max(MIN_WIDTH, int(width))
        height = max(MIN_HEIGHT, int(height))
        if (width, height) == (self.width, self.height) and x is None and y is None:
            return
        self.width, self.height = width, height
        self.style.width, self.style.height = width, height
        # 不给坐标时只改尺寸：窗口还没映射时 winfo_x/y 读出来是 0，
        # 拿它拼坐标会把窗口甩到屏幕左上角
        pos = f"+{int(x)}+{int(y)}" if x is not None and y is not None else ""
        try:
            self.win.geometry(f"{width}x{height}{pos}")
        except Exception:  # noqa: BLE001
            return
        self._relayout()

    def _on_release(self, _event=None) -> None:
        resized = self._resize is not None
        dragged = self._drag is not None
        self._resize = None
        self._drag = None
        if resized:
            self._autofit = False
            self._relayout()
            self._notify_resize()
            return
        if dragged and self.on_move is not None:
            try:
                self.on_move(self.win.winfo_x(), self.win.winfo_y())
            except Exception as exc:  # noqa: BLE001
                log.info("保存窗口位置失败：%s", exc)

    def _notify_resize(self) -> None:
        if self.on_style_change is not None and not self.stateless:
            try:
                self.on_style_change(self.style)
            except Exception as exc:  # noqa: BLE001
                log.info("保存窗口尺寸失败：%s", exc)

    # ---------- 内容 ----------
    def _post(self, fn) -> None:
        if self._closed:
            return
        try:
            self.root.after(0, fn)
        except Exception:  # noqa: BLE001
            pass                                  # 窗口已经销毁

    def _add_row(self, src: str, dst: str = "", kind: str = "normal",
                 ts: float | None = None, pairable: bool = False,
                 key: str | None = None) -> Row:
        self._next_uid += 1
        row = Row(uid=self._next_uid,
                  ts=float(ts) if ts is not None else time.time(),
                  src=src, dst=dst, kind=kind, pairable=pairable,
                  key=(key if key is not None else src).strip())
        self._rows.append(row)
        self._by_uid[row.uid] = row
        self._post(lambda uid=row.uid: self._render_row_by_uid(uid))
        self._trim_history()
        return row

    def _history_cap(self) -> int:
        limit = int(self.style.history_limit or 0)
        return limit if limit > 0 else HARD_HISTORY_CAP

    def _trim_history(self) -> None:
        """超出上限就丢掉最旧的几条：只删它们自己那几行，不整块重画。"""
        limit = self._history_cap()
        if len(self._rows) <= limit:
            return
        drop = len(self._rows) - limit
        removed, self._rows = self._rows[:drop], self._rows[drop:]
        for row in removed:
            self._by_uid.pop(row.uid, None)
            self._post(lambda uid=row.uid: self._drop_row_text(uid))

    def _mark(self, uid: int) -> tuple[str, str]:
        return f"r{uid}s", f"r{uid}e"

    def _render_row_by_uid(self, uid: int) -> None:
        row = self._by_uid.get(uid)
        if row is not None:
            self._render_row(row)

    def _render_row(self, row: Row) -> None:
        """只重画这一条（原文行 + 可能的译文行），其它条目一个字都不动。

        译文是**插在它那一行下面**的：新的一句已经出现在下面了，译文回来时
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
                self.text.mark_set(end, "insert")
                # end 用 left gravity：后面再往同一位置追加新行时，这一条的「末尾」
                # 不会被新内容推着往后跑（否则重画上一条会把下一条一起删掉）。
                self.text.mark_gravity(end, "left")
            self.text.mark_set(start, "insert")
            # 写自己这一块期间，起点必须钉住（left）；写完之后改回 right ——
            # 这样别的条目被重画、正好插在「这个位置」时，本条的起点会跟着往后
            # 让开，而不是把自己指到别人的文字上去。
            self.text.mark_gravity(start, "left")
            self._write_row(row)
            self.text.mark_set(end, "insert")
            self.text.mark_gravity(start, "right")
            self._mark_first_line()
            self.text.configure(state="disabled")
        except Exception:  # noqa: BLE001
            pass
        self._refresh_empty()
        self._keep_bottom()
        self._schedule_fit()

    def _schedule_fit(self) -> None:
        if not self._autofit or self._closed or self._fit_job is not None:
            return
        try:
            self._fit_job = self.win.after_idle(self._fit_content)
        except Exception:  # noqa: BLE001
            self._fit_job = None

    def _fit_content(self) -> None:
        """一次性窗口：内容多几行就把窗口往下拉长，最多到屏幕高度的六成。

        只长不缩：识别结果是一次性给全的，窗口跟着内容走即可；
        用户拖过边框（`_autofit=False`）之后就完全按用户的尺寸来。
        """
        self._fit_job = None
        if self._closed or not self._autofit:
            return
        try:
            self.text.update_idletasks()
            counted = self.text.count("1.0", "end", "update", "ypixels")
            pixels = int(counted[0] if isinstance(counted, tuple) else counted or 0)
            screen_h = int(self.win.winfo_screenheight())
        except Exception:  # noqa: BLE001
            return
        need = HEADER_H + GAP + pixels + PAD + 4
        cap = max(MIN_HEIGHT, int(screen_h * 0.6))
        target = max(self.height, min(cap, need))
        if target != self.height:
            self.apply_geometry(self.width, target)

    def _mark_first_line(self) -> None:
        """第一组不需要组间距：顶部那条缝只会让窗口看起来空了一截。"""
        try:
            self.text.tag_remove("first", "1.0", "end")
            self.text.tag_add("first", "1.0", "1.end")
        except Exception:  # noqa: BLE001
            pass

    def _write_row(self, row: Row) -> None:
        if row.kind in ("live", "live-dim") and not row.src:
            # 刚开口、一个字还没出来：只放一个光标，告诉用户「在听」
            self.text.insert("insert", "▍", ("caret", "live"))
            self.text.insert("insert", "\n", "live")
            return
        tag = {"error": "error", "note": "note",
               "live": "live", "live-dim": "live-dim"}.get(row.kind, "src")
        prefix = stamp(row.ts) if self.style.show_time else ""
        if prefix:
            # 时间戳与原文同一行：用 tab 对齐到固定列，换行后也接得上
            self.text.insert("insert", prefix, ("time", tag))
            self.text.insert("insert", "\t", tag)
        self.text.insert("insert", row.src, tag)
        if row.kind in ("live", "live-dim"):
            self.text.insert("insert", " ▍", ("caret", tag))
        self.text.insert("insert", "\n", tag)
        if row.dst:
            self.text.insert("insert", row.dst, "dst")
            self.text.insert("insert", "\n", "dst")

    def _redraw(self) -> None:
        if self._closed:
            return
        try:
            self.text.configure(state="normal")
            for name in list(self.text.mark_names()):
                if name.startswith("r") and name[-1] in "se" and name[1:-1].isdigit():
                    self.text.mark_unset(name)
            self.text.delete("1.0", "end")
            self.text.configure(state="disabled")
        except Exception:  # noqa: BLE001
            pass
        for row in list(self._rows):
            self._render_row(row)
        self._refresh_empty()

    def _refresh_empty(self) -> None:
        """没有任何内容时在中间放一句灰字，有内容立刻收掉。"""
        if self._closed:
            return
        try:
            if self._rows:
                self.empty_label.place_forget()
            else:
                top = HEADER_H + GAP
                bottom = max(top + 16, self.height - PAD + 4)
                self.empty_label.place(relx=0.5, y=top + (bottom - top) // 2 - 10,
                                       anchor="n")
        except Exception:  # noqa: BLE001
            pass

    def append(self, text: str, meta: dict | None = None, kind: str = "normal",
               pairable: bool = False) -> None:
        """追加普通文本（错误提示、OCR 原文、没有配对对象时的兜底）。

        文本里若带着换行，拆成多行、各占一条、共用同一个时间戳。
        pairable=True 时这些行会等着后来的译文按原句挂上来（图像识别用）。
        """
        ts = (meta or {}).get("ts")
        for part in split_lines(text):
            item = cap_text(part)
            if item:
                self._add_row(item, kind=kind, ts=ts, pairable=pairable, key=part)

    def set_translation(self, text: str, meta: dict | None = None) -> None:
        """把译文挂到**它自己那一句**原文下面。

        出口会把原句放在 meta["src"] 里：先按原句找最早一条还在等译文的行；
        找不到（老出口、原句被改写过）才退回「最早一条还在等的行」。
        译文不再按换行拆开分给好几行 —— 一句译文只属于一句原文。
        """
        item = cap_text(" ".join(split_lines(text)))
        if not item:
            return
        meta = meta or {}
        untranslated = bool(meta.get("untranslated"))
        target = self._find_pairable(str(meta.get("src") or ""))
        if target is None:
            if untranslated:
                # 原文已经不在窗口里了（被清掉 / 一次性窗口重开）：至少显示出来
                self.append(item, meta, kind="note")
            else:
                self.append(item, meta)
            return
        target.pairable = False               # 这一句的配对机会用掉了
        if untranslated:
            return                            # 翻译没出来：只留上面那行原文
        target.dst = item
        self._post(lambda uid=target.uid: self._render_row_by_uid(uid))

    def _find_pairable(self, src: str) -> Row | None:
        key = (src or "").strip()
        waiting = [row for row in self._rows if row.pairable and not row.dst and row.src]
        if key:
            for row in waiting:
                if row.key == key:
                    return row
            # 原句对不上：可能是旧出口没带原句以外的情形，比如原句被清洗过。
            # 宽松一点：去掉空白后再比一次
            squashed = "".join(key.split())
            for row in waiting:
                if "".join(row.key.split()) == squashed:
                    return row
        return waiting[0] if waiting else None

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
        row = self._add_row("", kind="live-dim", ts=ts, pairable=True)
        return row.uid

    def update_caption(self, stable: str, tentative: str = "") -> None:
        """滚动重解码的中间结果：只改「当前这一句」那一行。

        稳定部分正常浅色显示，整句都还没稳定时只显示更浅的猜测，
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
        src = cap_text(stable or tentative)
        kind = "live" if stable else "live-dim"
        if src == row.src and kind == row.kind:
            return                            # 没变化就不重画，省掉一次闪烁
        row.src = src
        row.key = src
        row.kind = kind
        self._post(lambda: self._render_row_by_uid(uid))

    def finish_caption(self, text: str | None = None) -> int | None:
        """这一句定稿：那一行从「还在听」变成正式原文，留在历史里等译文。

        返回被定稿的 uid。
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
            row.key = final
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
            self._mark_first_line()
            self.text.configure(state="disabled")
        except Exception:  # noqa: BLE001
            pass
        self._refresh_empty()

    def set_status(self, text: str, tone: str | None = None) -> None:
        """标题后面的小字 + 标题前的状态圆点。

        tone: ok（绿，在工作）/ idle（灰，暂停）/ busy（蓝）/ error（红）；
        不给就按文字猜：「识别中」→ ok，「已暂停」→ idle。
        """
        if self._closed:
            return
        if tone is None:
            if text in (tr("识别中"), "识别中"):
                tone = "ok"
            elif text in (tr("已暂停"), "已暂停"):
                tone = "idle"
            else:
                tone = "busy"
        self._status, self._tone = text, tone
        try:
            self.root.after(0, self._draw_chrome)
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
            self.text.yview_scroll(-steps * 2, "units")
        except Exception:  # noqa: BLE001
            pass
        self.scroll.wake()
        return "break"

    def _keep_bottom(self) -> None:
        if self._follow:
            try:
                self.text.see("end")
            except Exception:  # noqa: BLE001
                pass

    # ---------- 复制 / 清理 ----------
    def copy_text(self) -> str:
        """窗口内容的纯文本（顺序与显示一致）。

        扬声器窗口开着时间戳时，时间戳跟着一起拷、译文缩进对齐；
        一次性窗口（图像识别）只拷原文 / 译文本身，不带任何前缀。
        """
        out: list[str] = []
        with_time = self.style.show_time and not self.stateless
        for row in self._rows:
            if row.kind in ("live", "live-dim") and not row.src:
                continue
            if row.src:
                prefix = stamp(row.ts) if with_time else ""
                out.append(f"{prefix}  {row.src}" if prefix else row.src)
            if row.dst:
                if with_time:
                    out.append(" " * 10 + row.dst)
                elif self.stateless:
                    out.append(row.dst)
                else:
                    out.append("  " + row.dst)
        return "\n".join(out)

    def copy_all(self) -> bool:
        """把窗口里现有的内容整块写进剪贴板。空窗口什么都不做。"""
        text = self.copy_text()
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
        """右上角齿轮：一块与窗口同底色的圆角浮层，改完立刻生效并落盘。

        控件全是自绘的（步进器、滑块、开关、分段按钮）：经典 Tk 的 Spinbox /
        Scale / Checkbutton 在 Windows 上是原生灰白样式，放在深色浮层里就是
        一块块黑底白框；ttk.Combobox 的下拉在置顶无边框窗口里还会被挡住。
        """
        if self._closed:
            return
        if self._style_win is not None:
            self._close_style_menu()
            return
        view = self._view_palette
        bg = self._bg
        field = _blend(bg, view.text, 0.07)
        family = self.style.font_family
        small = (family, 9)

        win = tk.Toplevel(self.win)
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=self._outline)
        self._style_win = win
        self._place_buttons()

        body = tk.Frame(win, bg=bg)
        body.pack(fill="both", expand=True, padx=1, pady=1)

        head = tk.Frame(body, bg=bg)
        head.pack(fill="x", padx=14, pady=(12, 4))
        tk.Label(head, text=tr("窗口显示设置"), bg=bg, fg=view.text,
                 font=(family, 10, "bold")).pack(side="left")

        pending: dict = {"job": None}

        def commit_now() -> None:
            pending["job"] = None
            self.apply_style(self.style)        # 顺带做一次钳制
            if self.on_style_change is not None and not self.stateless:
                try:
                    self.on_style_change(self.style)
                except Exception as exc:  # noqa: BLE001
                    log.info("保存窗口样式失败：%s", exc)

        def commit() -> None:
            """连续点 +/−、拖滑块时别每一下都重画整窗再落盘：合并 250 ms。"""
            if pending["job"] is not None:
                try:
                    win.after_cancel(pending["job"])
                except Exception:  # noqa: BLE001
                    pass
            try:
                pending["job"] = win.after(250, commit_now)
            except Exception:  # noqa: BLE001
                commit_now()

        def section(text: str) -> tk.Frame:
            tk.Label(body, text=text, bg=bg, fg=view.text_dim, font=(family, 8, "bold"),
                     anchor="w").pack(fill="x", padx=14, pady=(10, 2))
            frame = tk.Frame(body, bg=bg)
            frame.pack(fill="x", padx=14)
            frame.columnconfigure(1, weight=1)
            return frame

        def label(parent, text: str, row: int) -> None:
            tk.Label(parent, text=text, bg=bg, fg=view.text, font=small,
                     anchor="w").grid(row=row, column=0, sticky="w", pady=4,
                                      padx=(0, 16))

        def set_attr(name: str, value) -> None:
            setattr(self.style, name, value)
            commit()

        # 文字
        text_box = section(tr("文字"))
        label(text_box, tr("字号"), 0)
        size_step = _Stepper(text_box, self.style.font_size, 8, 32, 1, view, bg, field,
                             small, lambda v: set_attr("font_size", v))
        size_step.grid(row=0, column=1, sticky="e")
        label(text_box, tr("行高像素"), 1)
        line_step = _Stepper(text_box, self.style.line_height, 12, 64, 1, view, bg, field,
                             small, lambda v: set_attr("line_height", v))
        line_step.grid(row=1, column=1, sticky="e")

        # 窗口
        win_box = section(tr("窗口"))
        label(win_box, tr("不透明度"), 0)
        alpha = _Slider(win_box, self.style.opacity, 0.3, 1.0, view, bg,
                        lambda v: set_attr("opacity", round(v, 2)), width=132)
        alpha.grid(row=0, column=1, sticky="e")

        label(win_box, tr("配色"), 1)
        seg = tk.Frame(win_box, bg=bg)
        seg.grid(row=1, column=1, sticky="e")
        theme_buttons: dict[str, RoundButton] = {}

        def pick_theme(value: str) -> None:
            for key, btn in theme_buttons.items():
                btn.set_kind("primary" if key == value else "secondary")
            set_attr("theme", value)

        for value, text in (("auto", tr("自动")), ("dark", tr("深色")),
                            ("light", tr("浅色"))):
            btn = RoundButton(seg, text, lambda v=value: pick_theme(v), view,
                              kind="primary" if self.style.theme == value else "secondary",
                              width=46, height=26, radius=7, font=(family, 9), bg=bg)
            btn.pack(side="left", padx=(4, 0))
            theme_buttons[value] = btn

        toggles = tk.Frame(body, bg=bg)
        toggles.pack(fill="x", padx=12, pady=(6, 0))
        bar_var = tk.BooleanVar(value=self.style.show_scrollbar)
        ToggleSwitch(toggles, tr("显示滚动条"), bar_var, view,
                     command=lambda: set_attr("show_scrollbar", bool(bar_var.get())),
                     bg=bg, font=small).pack(anchor="w", pady=2)
        time_var = tk.BooleanVar(value=self.style.show_time)
        hist_step: _Stepper | None = None
        if not self.stateless:
            ToggleSwitch(toggles, tr("显示时间戳"), time_var, view,
                         command=lambda: set_attr("show_time", bool(time_var.get())),
                         bg=bg, font=small).pack(anchor="w", pady=2)
            hist_box = section(tr("历史"))
            label(hist_box, tr("保留条数"), 0)
            hist_step = _Stepper(
                hist_box, self.style.history_limit, 0, 5000, 50, view, bg, field, small,
                lambda v: set_attr("history_limit", v),
                fmt=lambda v: tr("无限") if v <= 0 else str(v))
            hist_step.grid(row=0, column=1, sticky="e")

        foot = tk.Frame(body, bg=bg)
        foot.pack(fill="x", padx=14, pady=(14, 12))

        def do_reset() -> None:
            fresh = PinStyle(width=self.width, height=self.height)
            for name in ("font_size", "line_height", "opacity", "theme",
                         "show_scrollbar"):
                setattr(self.style, name, getattr(fresh, name))
            if not self.stateless:
                self.style.show_time = fresh.show_time
                self.style.history_limit = fresh.history_limit
            size_step.set(fresh.font_size)
            line_step.set(fresh.line_height)
            alpha.set(fresh.opacity)
            bar_var.set(fresh.show_scrollbar)
            time_var.set(fresh.show_time)
            if hist_step is not None:
                hist_step.set(fresh.history_limit)
            for key, btn in theme_buttons.items():
                btn.set_kind("primary" if key == fresh.theme else "secondary")
            commit()

        RoundButton(foot, tr("恢复默认"), do_reset, view, kind="ghost", width=78,
                    height=28, radius=8, font=small, bg=bg).pack(side="left")
        RoundButton(foot, tr("完成"), self._close_style_menu, view, kind="primary",
                    width=64, height=28, radius=8, font=(family, 9, "bold"),
                    bg=bg).pack(side="right")

        win.bind("<Escape>", lambda _e: self._close_style_menu())

        try:
            win.update_idletasks()
            self._place_style_menu()
            win.deiconify()
            win.lift()
        except Exception:  # noqa: BLE001
            pass
        self._mouse_was_down = True           # 打开它的那一下点击不算「点外面」
        self._watch_outside_click()

    def _place_style_menu(self, wx: int | None = None, wy: int | None = None) -> None:
        """面板贴着窗口右上角往下放；屏幕底部放不下就翻到窗口上方。

        窗口拖动 / 缩放时也走这里，所以面板始终跟着窗口。
        """
        win = self._style_win
        if win is None:
            return
        try:
            wx = self.win.winfo_x() if wx is None else wx
            wy = self.win.winfo_y() if wy is None else wy
            pw, ph = win.winfo_reqwidth(), win.winfo_reqheight()
            px = wx + max(0, self.width - pw - 6)
            py = wy + HEADER_H + 2
            if py + ph > self.win.winfo_screenheight() - 8:
                py = max(0, wy - ph - 6)
            win.geometry(f"+{int(px)}+{int(py)}")
        except Exception:  # noqa: BLE001
            pass

    def _inside(self, widget, x: int, y: int) -> bool:
        try:
            left, top = widget.winfo_rootx(), widget.winfo_rooty()
            return (left <= x < left + widget.winfo_width()
                    and top <= y < top + widget.winfo_height())
        except Exception:  # noqa: BLE001
            return False

    def _watch_outside_click(self) -> None:
        """面板开着时每 60 ms 看一眼鼠标：在面板和字幕窗以外的任何地方按下就收起。

        面板是无边框、不抢焦点的置顶窗口，收不到 <FocusOut>；别的程序里的点击 Tk
        也看不见，所以直接问系统「鼠标键现在是不是按着」。点在字幕窗上不收：
        那多半是在拖窗口，面板会跟着一起走。
        """
        win = self._style_win
        if win is None or self._closed:
            return
        try:
            state = ctypes.windll.user32.GetAsyncKeyState
            down = any(state(vk) & 0x8000 for vk in (0x01, 0x02, 0x04))
        except Exception:  # noqa: BLE001
            return                            # 不是 Windows：只能靠「完成」/ Esc
        if down and not self._mouse_was_down:
            x, y = self._pointer_root()
            if not (self._inside(win, x, y) or self._inside(self.win, x, y)):
                self._close_style_menu()
                return
        self._mouse_was_down = down
        try:
            win.after(60, self._watch_outside_click)
        except Exception:  # noqa: BLE001
            pass

    def _close_style_menu(self) -> None:
        win, self._style_win = self._style_win, None
        if win is not None:
            try:
                win.destroy()
            except Exception:  # noqa: BLE001
                pass
        if not self._closed:
            self._place_buttons()
            self._schedule_hover_check()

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
        for job in (self._hover_job, self._layout_job, self._fit_job):
            if job is not None:
                try:
                    self.win.after_cancel(job)
                except Exception:  # noqa: BLE001
                    pass
        self._hover_job = self._layout_job = self._fit_job = None
        try:
            self.win.destroy()
        except Exception:  # noqa: BLE001
            pass
