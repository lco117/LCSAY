"""外观：深/浅两套调色板 + ttk 样式装配 + 自绘圆角控件。

为什么不用 `ttk.Style` 的默认主题：Windows 的 `vista` 主题把颜色写死在系统
视觉样式里，`background` 改了不生效。要真深色只能切到 `clam`，它是纯 Tk 绘制，
每个部件的颜色都能配。代价是原生观感丢了，所以圆角按钮、状态胶囊、电平条
这些"看起来像样"的部分自己用 Canvas 画。
"""

from __future__ import annotations

import math
import tkinter as tk
from dataclasses import dataclass
from tkinter import font as tkfont
from tkinter import ttk

from .fonts import resolve as _resolve_font

BASE_FONT = _resolve_font()      # 随包的 Noto Sans SC，失败回退系统字体
BASE_SIZE = 11
TITLE_SIZE = 17
CAPTION_SIZE = 13


@dataclass(frozen=True)
class Palette:
    name: str
    label: str
    bg: str            # 窗口底色
    surface: str       # 卡片
    surface_alt: str   # 次级控件（输入框、未选中标签）
    border: str
    text: str
    text_dim: str
    accent: str
    accent_fg: str
    danger: str
    ok: str
    track: str
    hover: str

    def to_dict(self) -> dict:
        return {"name": self.name}


DARK = Palette(
    name="dark", label="深色",
    bg="#0e1318", surface="#161e26", surface_alt="#1d2731", border="#2a3743",
    text="#e7eef5", text_dim="#93a4b5",
    accent="#4da3ff", accent_fg="#08121b",
    danger="#ff6f6f", ok="#4dd4a8",
    track="#1f2a34", hover="#243342",
)

LIGHT = Palette(
    name="light", label="浅色",
    bg="#f2f5f8", surface="#ffffff", surface_alt="#eaeff5", border="#d5dee7",
    text="#18222c", text_dim="#5b6a79",
    accent="#2f7fe0", accent_fg="#ffffff",
    danger="#d64545", ok="#12876a",
    track="#e3e9f0", hover="#dde6ef",
)

PALETTES = {DARK.name: DARK, LIGHT.name: LIGHT}


def palette_for(name: str | None) -> Palette:
    return PALETTES.get((name or "").strip().lower(), DARK)


def apply_style(root: tk.Misc, palette: Palette) -> ttk.Style:
    """把调色板灌进 ttk，并把 Tk 默认字体放大一档。"""
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    p = palette
    root.configure(bg=p.bg)

    for name, size, weight in (("TkDefaultFont", BASE_SIZE, "normal"),
                               ("TkTextFont", BASE_SIZE, "normal"),
                               ("TkMenuFont", BASE_SIZE, "normal"),
                               ("TkHeadingFont", BASE_SIZE, "bold")):
        try:
            tkfont.nametofont(name).configure(family=BASE_FONT, size=size, weight=weight)
        except tk.TclError:
            pass

    style.configure(".", background=p.bg, foreground=p.text,
                    fieldbackground=p.surface, bordercolor=p.border,
                    lightcolor=p.surface_alt, darkcolor=p.surface_alt,
                    troughcolor=p.track, focuscolor=p.accent,
                    selectbackground=p.accent, selectforeground=p.accent_fg,
                    insertcolor=p.text)

    style.configure("TFrame", background=p.bg)
    style.configure("Card.TFrame", background=p.surface)
    style.configure("CardAlt.TFrame", background=p.surface_alt)
    style.configure("TLabel", background=p.bg, foreground=p.text)
    style.configure("Dim.TLabel", background=p.bg, foreground=p.text_dim)
    style.configure("Title.TLabel", background=p.bg, foreground=p.text,
                    font=(BASE_FONT, TITLE_SIZE, "bold"))
    style.configure("H1.TLabel", background=p.bg, foreground=p.text,
                    font=(BASE_FONT, CAPTION_SIZE, "bold"))
    style.configure("Caption.TLabel", background=p.bg, foreground=p.text,
                    font=(BASE_FONT, CAPTION_SIZE))
    style.configure("Card.TLabel", background=p.surface, foreground=p.text)
    style.configure("CardTitle.TLabel", background=p.surface, foreground=p.text,
                    font=(BASE_FONT, TITLE_SIZE, "bold"))
    style.configure("CardCaption.TLabel", background=p.surface, foreground=p.text,
                    font=(BASE_FONT, CAPTION_SIZE))
    style.configure("CardHint.TLabel", background=p.surface, foreground=p.text_dim)
    style.configure("CardDim.TLabel", background=p.surface, foreground=p.text_dim)

    style.configure("TButton", background=p.surface_alt, foreground=p.text,
                    bordercolor=p.border, padding=(14, 7), relief="flat")
    style.map("TButton",
              background=[("active", p.hover), ("disabled", p.surface)],
              foreground=[("disabled", p.text_dim)])

    style.configure("TEntry", fieldbackground=p.surface, foreground=p.text,
                    bordercolor=p.border, padding=(8, 5), insertcolor=p.text)
    style.map("TEntry", fieldbackground=[("disabled", p.surface_alt)])

    style.configure("TCombobox", fieldbackground=p.surface, background=p.surface_alt,
                    foreground=p.text, arrowcolor=p.text_dim, padding=(8, 5),
                    bordercolor=p.border)
    style.map("TCombobox",
              fieldbackground=[("readonly", p.surface), ("disabled", p.surface_alt)],
              foreground=[("readonly", p.text), ("disabled", p.text_dim)],
              selectbackground=[("readonly", p.surface)],
              selectforeground=[("readonly", p.text)])

    style.configure("TSpinbox", fieldbackground=p.surface, background=p.surface_alt,
                    foreground=p.text, arrowcolor=p.text_dim, padding=(8, 5),
                    bordercolor=p.border)

    style.configure("TCheckbutton", background=p.bg, foreground=p.text,
                    focuscolor=p.bg, indicatorcolor=p.surface,
                    indicatorforeground=p.accent_fg, indicatormargin=(0, 2, 8, 2))
    style.map("TCheckbutton",
              background=[("active", p.bg)],
              indicatorcolor=[("selected", p.accent), ("!selected", p.surface)],
              indicatorforeground=[("selected", "#ffffff"),
                                   ("!selected", p.text_dim)],
              foreground=[("disabled", p.text_dim), ("active", p.text)])

    style.configure("TNotebook", background=p.bg, bordercolor=p.border,
                    tabmargins=(0, 8, 0, 0), borderwidth=0)
    style.configure("TNotebook.Tab", background=p.surface_alt, foreground=p.text_dim,
                    padding=(20, 10), borderwidth=0, font=(BASE_FONT, BASE_SIZE, "normal"))
    style.map("TNotebook.Tab",
              background=[("selected", p.surface)],
              foreground=[("selected", p.text)],
              expand=[("selected", (0, 0, 0, 0))])

    style.configure("TProgressbar", background=p.accent, troughcolor=p.track,
                    bordercolor=p.border, lightcolor=p.accent, darkcolor=p.accent)
    style.configure("TLabelframe", background=p.bg, bordercolor=p.border, borderwidth=1)
    style.configure("TLabelframe.Label", background=p.bg, foreground=p.text_dim,
                    font=(BASE_FONT, BASE_SIZE, "bold"))
    style.configure("Treeview", background=p.surface, fieldbackground=p.surface,
                    foreground=p.text, bordercolor=p.border, borderwidth=0,
                    rowheight=28, font=(BASE_FONT, BASE_SIZE))
    style.map("Treeview",
              background=[("selected", p.accent)],
              foreground=[("selected", p.accent_fg)])
    style.configure("Treeview.Heading", background=p.surface_alt, foreground=p.text_dim,
                    relief="flat", borderwidth=0, padding=(8, 6),
                    font=(BASE_FONT, BASE_SIZE - 1, "bold"))
    style.map("Treeview.Heading", background=[("active", p.hover)])
    style.configure("TSeparator", background=p.border)
    style.configure("Vertical.TScrollbar", background=p.surface_alt,
                    troughcolor=p.surface, arrowcolor=p.surface,
                    bordercolor=p.surface, lightcolor=p.surface_alt,
                    darkcolor=p.surface_alt, gripcount=0)
    style.map("Vertical.TScrollbar", background=[("active", p.hover)])
    style.configure("TScrollbar", background=p.surface_alt, troughcolor=p.bg,
                    arrowcolor=p.text_dim, bordercolor=p.bg)

    # 下拉列表是经典 listbox，配色得单独给
    root.option_add("*TCombobox*Listbox.background", p.surface)
    root.option_add("*TCombobox*Listbox.foreground", p.text)
    root.option_add("*TCombobox*Listbox.selectBackground", p.accent)
    root.option_add("*TCombobox*Listbox.selectForeground", p.accent_fg)
    root.option_add("*TCombobox*Listbox.font", (BASE_FONT, BASE_SIZE))
    return style


# ---------------------------------------------------------------- 自绘控件
def _blend(color: str, other: str, ratio: float) -> str:
    """把两个 #rrggbb 按比例混合；ratio=0 → color，1 → other。"""
    def parts(c: str):
        c = c.lstrip("#")
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))

    a, b = parts(color), parts(other)
    mixed = tuple(round(x + (y - x) * ratio) for x, y in zip(a, b, strict=True))
    return "#{:02x}{:02x}{:02x}".format(*mixed)


def round_rect(canvas: tk.Canvas, x0, y0, x1, y1, radius, **kw):
    """在 Canvas 上画圆角矩形（smooth 多边形，半径 ≤ 12 时看不出折线）。"""
    r = max(0, min(radius, (x1 - x0) / 2, (y1 - y0) / 2))
    points = [
        x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r,
        x1, y1 - r, x1, y1, x1 - r, y1,
        x0 + r, y1, x0, y1, x0, y1 - r,
        x0, y0 + r, x0, y0,
    ]
    return canvas.create_polygon(points, smooth=True, splinesteps=24, **kw)


class IconButton(tk.Canvas):
    """只有图标的方形按钮（日志页的刷新 / 打开文件夹用）。

    为什么不用字符图标：Segoe MDL2 在部分精简系统上缺字，emoji 在 Tk 8.6 上
    只会画成黑白方块，字形还得看系统字体回退——都不如自己画两条线稳。
    字形是矢量的，跟着 palette 走色，深浅两套主题都不用另做图。

    没有文字就必须有 hover 提示，否则用户只能靠猜：tooltip 延迟 500 ms 弹出，
    鼠标移开或窗口失焦都收掉。
    """

    GLYPHS = ("refresh", "folder", "copy", "gear", "close")

    def __init__(self, parent, glyph: str, command=None, palette: Palette = DARK,
                 size: int = 30, bg: str | None = None, tooltip: str = "") -> None:
        self.palette = palette
        self.glyph = glyph if glyph in self.GLYPHS else "refresh"
        self.size = int(size)
        self.command = command
        self._bg = bg or palette.bg
        self._hover = False
        self._pressed = False
        self._tip: tk.Frame | None = None
        self._tip_job = None
        super().__init__(parent, width=self.size, height=self.size, bd=0,
                         highlightthickness=0, bg=self._bg, cursor="hand2")
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        if tooltip:
            self._tip_text = tooltip
        self._draw()

    # ---------- 绘制 ----------
    def _draw(self) -> None:
        p = self.palette
        s = self.size
        self.delete("all")
        if self._hover:
            # 悬停底色从按钮自己的底色往文字色混一点：放在什么底色上都看得出来，
            # 不会在浅灰卡片上变成一个突兀的深色方块
            round_rect(self, 1, 1, s - 1, s - 1, 7,
                       fill=_blend(self._bg, p.text, 0.10), outline="")
        stroke = p.accent if (self._hover or self._pressed) else p.text_dim
        if self.glyph == "close" and (self._hover or self._pressed):
            stroke = p.danger
        if self.glyph == "refresh":
            self._draw_refresh(s, stroke, p)
        elif self.glyph == "copy":
            self._draw_copy(s, stroke, p)
        elif self.glyph == "gear":
            self._draw_gear(s, stroke, p)
        elif self.glyph == "close":
            self._draw_close(s, stroke)
        else:
            self._draw_folder(s, stroke, p)

    def _draw_refresh(self, s: int, stroke: str, p: Palette) -> None:
        pad = s * 0.26
        box = (pad, pad, s - pad, s - pad)
        self.create_arc(*box, start=55, extent=280, style="arc",
                        outline=stroke, width=2)
        # 箭头接在弧的起点上，方向沿圆的切线 —— 一眼就是「转一圈」
        cx = cy = s / 2
        radius = (s - 2 * pad) / 2
        angle = math.radians(55)
        px, py = cx + radius * math.cos(angle), cy - radius * math.sin(angle)
        tangent = (-math.sin(angle), -math.cos(angle))       # 屏幕坐标（y 向下）
        length, half = s * 0.20, s * 0.11
        tx, ty = px + tangent[0] * length, py + tangent[1] * length
        nx, ny = -tangent[1], tangent[0]
        self.create_polygon(
            tx, ty,
            px + nx * half, py + ny * half,
            px - nx * half, py - ny * half,
            fill=stroke, outline="")

    def _draw_copy(self, s: int, stroke: str, p: Palette) -> None:
        """两张纸叠着：后面那张只露右上，前面那张用底色盖住它 —— 复制。"""
        round_rect(self, s * 0.30, s * 0.16, s * 0.84, s * 0.70, 3,
                   outline=stroke, width=2, fill="")
        round_rect(self, s * 0.16, s * 0.30, s * 0.70, s * 0.84, 3,
                   outline=stroke, width=2, fill=self._bg)

    def _draw_gear(self, s: int, stroke: str, p: Palette) -> None:
        """齿轮：一个圆环 + 八颗齿 + 中心小孔。18 px 下齿画成短线最清楚。"""
        cx = cy = s / 2
        ring = s * 0.20
        self.create_oval(cx - ring, cy - ring, cx + ring, cy + ring,
                         outline=stroke, width=2)
        inner = s * 0.07
        self.create_oval(cx - inner, cy - inner, cx + inner, cy + inner,
                         outline=stroke, width=2)
        for index in range(8):
            angle = math.radians(index * 45)
            r1, r2 = s * 0.30, s * 0.40
            self.create_line(cx + r1 * math.cos(angle), cy + r1 * math.sin(angle),
                             cx + r2 * math.cos(angle), cy + r2 * math.sin(angle),
                             fill=stroke, width=2)

    def _draw_close(self, s: int, stroke: str) -> None:
        """关闭：两条交叉的短线，和齿轮 / 复制同样的线宽与留白。"""
        a, b = s * 0.32, s * 0.68
        self.create_line(a, a, b, b, fill=stroke, width=2, capstyle="round")
        self.create_line(a, b, b, a, fill=stroke, width=2, capstyle="round")

    def _draw_folder(self, s: int, stroke: str, p: Palette) -> None:
        x0, x1 = s * 0.17, s * 0.83
        top, bottom = s * 0.31, s * 0.74
        # 上面那道「标签」用实心，主体用描边：30 px 下这样最像文件夹
        self.create_polygon(x0, top, x0 + s * 0.30, top, x0 + s * 0.38, top + s * 0.07,
                            x0, top + s * 0.07, fill=stroke, outline="")
        round_rect(self, x0, top + s * 0.07, x1, bottom, 3,
                   outline=stroke, width=2, fill="")

    # ---------- 交互 ----------
    def _on_enter(self, _event=None) -> None:
        self._hover = True
        self._draw()
        self._schedule_tip()

    def _on_leave(self, _event=None) -> None:
        self._hover = False
        self._clear_tip()
        self._draw()

    def _on_press(self, _event=None) -> None:
        self._pressed = True
        self._draw()

    def _on_release(self, _event=None) -> None:
        was_pressed, self._pressed = self._pressed, False
        self._draw()
        if was_pressed and callable(self.command):
            self.command()

    # ---------- hover 提示 ----------
    def _schedule_tip(self) -> None:
        text = getattr(self, "_tip_text", "")
        if not text or self._tip_job is not None:
            return
        try:
            self._tip_job = self.after(500, lambda: self._show_tip(text))
        except tk.TclError:
            self._tip_job = None

    def _show_tip(self, text: str) -> None:
        """悬停提示也画在主窗口里（一个小 Frame），不开 Toplevel。

        Toplevel 版本的提示虽然不抓指针，但它是个独立窗口：切窗口时它可能被留在
        最上层，主窗口回来还要重绘一遍 —— 界面上就是一闪。画在窗口里最省事。
        """
        self._tip_job = None
        if not self._hover or not text:
            return
        try:
            if self._tip is not None or not self.winfo_exists():
                return
        except tk.TclError:
            return
        p = self.palette
        top = self.winfo_toplevel()
        tip = tk.Frame(top, bg=p.surface_alt, highlightthickness=1,
                       highlightbackground=p.border)
        tk.Label(tip, text=text, bg=p.surface_alt, fg=p.text,
                 font=(BASE_FONT, 9), padx=8, pady=4).pack()
        self._tip = tip
        tip.update_idletasks()
        width, height = tip.winfo_reqwidth(), tip.winfo_reqheight()
        x = self.winfo_rootx() - top.winfo_rootx() + self.winfo_width() - width
        y = self.winfo_rooty() - top.winfo_rooty() + self.winfo_height() + 4
        if y + height > top.winfo_height() - 6:
            y = self.winfo_rooty() - top.winfo_rooty() - height - 4
        tip.place(x=max(4, x), y=max(4, y))
        tip.lift()

    def _clear_tip(self) -> None:
        job, self._tip_job = self._tip_job, None
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:                   # noqa: BLE001
                pass
        tip, self._tip = self._tip, None
        if tip is not None:
            try:
                tip.destroy()
            except Exception:                   # noqa: BLE001
                pass

    def set_palette(self, palette: Palette, bg: str | None = None) -> None:
        self.palette = palette
        self._bg = bg or palette.bg
        self.configure(bg=self._bg)
        self._draw()

    def destroy(self) -> None:
        self._clear_tip()
        super().destroy()


class RoundButton(tk.Canvas):
    """扁平圆角按钮。tk.Button 在 clam 主题下无法圆角，所以自己画。"""

    KINDS = ("primary", "secondary", "ghost", "danger")

    def __init__(self, parent, text: str, command=None, palette: Palette = DARK,
                 kind: str = "primary", width: int = 168, height: int = 42,
                 radius: int = 11, font=None, bg: str | None = None,
                 image: tk.PhotoImage | None = None, image_gap: int = 7) -> None:
        self._palette = palette
        self._parent_bg = bg or palette.bg
        self._image = image
        self._image_gap = int(image_gap)
        super().__init__(parent, width=width, height=height, bg=self._parent_bg,
                         highlightthickness=0, bd=0, cursor="hand2")
        self._text = text
        self._command = command
        self._kind = kind if kind in self.KINDS else "primary"
        self._radius = radius
        self._font = font or (BASE_FONT, BASE_SIZE, "bold")
        self._enabled = True
        self._hover = False
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self._draw()

    # ---------- 颜色 ----------
    def _colors(self) -> tuple[str, str]:
        p = self._palette
        if not self._enabled:
            return p.surface_alt, p.text_dim
        if self._kind == "primary":
            base, fg = p.accent, p.accent_fg
            return (_blend(base, "#ffffff", 0.15) if self._hover else base), fg
        if self._kind == "danger":
            base, fg = p.danger, p.accent_fg
            return (_blend(base, "#ffffff", 0.12) if self._hover else base), fg
        if self._kind == "ghost":
            return (p.surface if self._hover else self._parent_bg), p.text_dim
        base, fg = p.surface_alt, p.text
        return (p.hover if self._hover else base), fg

    # ---------- 绘制 ----------
    def _draw(self) -> None:
        self.delete("all")
        bg, fg = self._colors()
        w = int(self["width"])
        h = int(self["height"])
        round_rect(self, 1, 1, w - 1, h - 1, self._radius, fill=bg, outline=bg)
        if self._image is None:
            self.create_text(w / 2, h / 2, text=self._text, fill=fg, font=self._font)
            return
        # 带图标：图标 + 间距 + 文字整体居中，而不是各自居中
        try:
            text_w = tkfont.Font(font=self._font).measure(self._text)
        except Exception:                       # noqa: BLE001
            text_w = len(self._text) * 10
        icon_w = int(self._image.width())
        total = icon_w + self._image_gap + text_w
        left = (w - total) / 2
        self.create_image(left, h / 2, image=self._image, anchor="w")
        self.create_text(left + icon_w + self._image_gap, h / 2, text=self._text,
                         fill=fg, font=self._font, anchor="w")

    def configure_text(self, text: str) -> None:
        self._text = text
        self._draw()

    def set_kind(self, kind: str) -> None:
        """换按钮种类（分段选择里「选中 / 未选中」靠它切换）。"""
        kind = kind if kind in self.KINDS else "primary"
        if kind != self._kind:
            self._kind = kind
            self._draw()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self.configure(cursor="hand2" if enabled else "arrow")
        self._draw()

    def set_palette(self, palette: Palette, bg: str | None = None) -> None:
        self._palette = palette
        self._parent_bg = bg or palette.bg
        self.configure(bg=self._parent_bg)
        self._draw()

    # ---------- 交互 ----------
    def _on_enter(self, _e=None) -> None:
        self._hover = True
        self._draw()

    def _on_leave(self, _e=None) -> None:
        self._hover = False
        self._draw()

    def _on_press(self, _e=None) -> None:
        if not self._enabled:
            return
        self.move("all", 0, 1)

    def _on_release(self, _e=None) -> None:
        if not self._enabled:
            return
        self._draw()
        if callable(self._command):
            self._command()


class StatusPill(tk.Canvas):
    """状态胶囊：一个圆点 + 一句话（就绪 / 录音中 / 翻译中…）。"""

    def __init__(self, parent, palette: Palette = DARK, text: str = "就绪",
                 tone: str = "dim", height: int = 30, bg: str | None = None) -> None:
        self._palette = palette
        self._parent_bg = bg or palette.bg
        super().__init__(parent, width=150, height=height, bg=self._parent_bg,
                         highlightthickness=0, bd=0)
        self._text = text
        self._tone = tone
        self._height = height
        self._font = (BASE_FONT, BASE_SIZE - 1, "bold")
        self._draw()

    def _tone_color(self) -> str:
        p = self._palette
        return {"ok": p.ok, "warn": "#f0b429", "accent": p.accent,
                "danger": p.danger}.get(self._tone, p.text_dim)

    def _draw(self) -> None:
        self.delete("all")
        p = self._palette
        font = tkfont.Font(family=self._font[0], size=self._font[1],
                           weight=self._font[2])
        width = font.measure(self._text) + 46
        h = self._height
        self.configure(width=width)
        round_rect(self, 1, 1, width - 1, h - 1, h // 2,
                   fill=p.surface, outline=p.border)
        r = 4
        cx = 16
        self.create_oval(cx - r, h / 2 - r, cx + r, h / 2 + r,
                         fill=self._tone_color(), outline="")
        self.create_text(cx + 10, h / 2, text=self._text, anchor="w",
                         fill=p.text, font=self._font)

    def configure_pill(self, text: str, tone: str = "dim") -> None:
        self._text = text
        self._tone = tone
        self._draw()

    def set_palette(self, palette: Palette, bg: str | None = None) -> None:
        self._palette = palette
        self._parent_bg = bg or palette.bg
        self.configure(bg=self._parent_bg)
        self._draw()


class LevelBar(tk.Canvas):
    """圆形端点的电平条（输入音量）。"""

    def __init__(self, parent, palette: Palette = DARK, height: int = 12,
                 bg: str | None = None) -> None:
        self._palette = palette
        self._parent_bg = bg or palette.bg
        super().__init__(parent, height=height, bg=self._parent_bg,
                         highlightthickness=0, bd=0)
        self._level = 0.0
        self._height = height
        self.bind("<Configure>", lambda _e: self._draw())

    def set_level(self, ratio: float) -> None:
        ratio = max(0.0, min(1.0, float(ratio)))
        if abs(ratio - self._level) < 0.004:
            return
        self._level = ratio
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        p = self._palette
        w = max(1, self.winfo_width())
        h = self._height
        track = _blend(p.surface, p.text, 0.14)
        round_rect(self, 0, 0, w, h, h // 2, fill=track, outline=track)
        if self._level > 0.002:
            end = max(h, w * self._level)
            color = p.accent if self._level < 0.85 else p.danger
            round_rect(self, 0, 0, end, h, h // 2, fill=color, outline=color)

    def set_palette(self, palette: Palette, bg: str | None = None) -> None:
        self._palette = palette
        self._parent_bg = bg or palette.bg
        self.configure(bg=self._parent_bg)
        self._draw()


class SegmentedTabs(tk.Canvas):
    """自绘分段页签（替代 ttk.Notebook）。

    clam 主题的 Notebook 会带一圈浅色边框与三角缺口，深色下很扎眼；而且它的
    tab 背景色在部分平台仍按系统视觉样式走。这个控件就是「一排胶囊 + 一条
    下划线」，命中区自己算，颜色完全来自调色板。
    """

    @property
    def labels(self) -> list[str]:
        """页签名字。向导跳页要按名字查序号，不能再数下标。"""
        return list(self._labels)

    def __init__(self, parent, labels: list[str], palette: Palette = DARK,
                 on_change=None, height: int = 40, bg: str | None = None) -> None:
        self._palette = palette
        self._parent_bg = bg or palette.bg
        super().__init__(parent, height=height, bg=self._parent_bg,
                         highlightthickness=0, bd=0)
        self._labels = list(labels)
        self._on_change = on_change
        self._height = height
        self._index = 0
        self._boxes: list[tuple[float, float, float, float]] = []
        self._font_active = (BASE_FONT, BASE_SIZE, "bold")
        self._font = (BASE_FONT, BASE_SIZE)
        self.bind("<Button-1>", self._on_click)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", lambda _e: self._draw())
        self._hover = -1
        self._layout()
        self._draw()          # 首帧就得画出来，否则页签是空的（踩过）

    # ---------- 布局 ----------
    def _measure(self, text: str, font) -> int:
        f = tkfont.Font(family=font[0], size=font[1],
                        weight=font[2] if len(font) > 2 else "normal")
        return f.measure(text)

    def _layout(self) -> None:
        self._boxes = []
        x = 2.0
        for i, label in enumerate(self._labels):
            font = self._font_active if i == self._index else self._font
            w = self._measure(label, font) + 34
            self._boxes.append((x, 4.0, x + w, self._height - 4.0))
            x += w + 6
        self.configure(width=int(x) + 2)

    def _draw(self) -> None:
        self.delete("all")
        p = self._palette
        self._layout()
        for i, (x0, y0, x1, y1) in enumerate(self._boxes):
            active = i == self._index
            hover = i == self._hover
            if active:
                fill, fg = p.surface, p.text
            elif hover:
                fill, fg = p.surface_alt, p.text
            else:
                fill, fg = self._parent_bg, p.text_dim
            round_rect(self, x0, y0, x1, y1, 10, fill=fill, outline=fill)
            font = self._font_active if active else self._font
            self.create_text((x0 + x1) / 2, (y0 + y1) / 2, text=self._labels[i],
                             fill=fg, font=font)
            if active:
                cy = y1 - 3
                round_rect(self, x0 + 14, cy - 1.5, x1 - 14, cy + 1.5, 2,
                           fill=p.accent, outline=p.accent)

    # ---------- 交互 ----------
    def _hit(self, x: float, y: float) -> int:
        for i, (x0, y0, x1, y1) in enumerate(self._boxes):
            if x0 <= x <= x1 and y0 <= y <= y1:
                return i
        return -1

    def _on_click(self, event) -> None:
        index = self._hit(event.x, event.y)
        if index >= 0:
            self.select(index)

    def _on_motion(self, event) -> None:
        index = self._hit(event.x, event.y)
        if index != self._hover:
            self._hover = index
            self._draw()

    def select(self, index: int) -> None:
        if not 0 <= index < len(self._labels):
            return
        self._index = index
        self._draw()
        if callable(self._on_change):
            self._on_change(index)

    @property
    def index(self) -> int:
        return self._index

    def set_palette(self, palette: Palette, bg: str | None = None) -> None:
        self._palette = palette
        self._parent_bg = bg or palette.bg
        self.configure(bg=self._parent_bg)
        self._draw()


class ToggleSwitch(tk.Canvas):
    """自绘开关（替代 ttk.Checkbutton）。

    clam 的 Checkbutton 指示器在深色下永远是白方块（`indicatorcolor` 只在部分
    主题生效），既刺眼又看不出选没选。开关形状反而更直观：一条轨道 + 一个滑块。
    """

    W, H = 42, 22

    def __init__(self, parent, text: str, variable: tk.BooleanVar,
                 palette: Palette = DARK, command=None, bg: str | None = None,
                 font=None) -> None:
        self._palette = palette
        self._parent_bg = bg or palette.bg
        super().__init__(parent, height=self.H + 6, bg=self._parent_bg,
                         highlightthickness=0, bd=0, cursor="hand2")
        self._text = text
        self._var = variable
        self._command = command
        self._font = font or (BASE_FONT, BASE_SIZE)
        self._hover = False
        self._label_font = tkfont.Font(family=self._font[0], size=self._font[1])
        self.configure(width=self.W + 10 + self._label_font.measure(text) + 4)
        self.bind("<Button-1>", self._on_click)
        self.bind("<Enter>", lambda _e: self._on_hover(True))
        self.bind("<Leave>", lambda _e: self._on_hover(False))
        self._trace = self._var.trace_add("write", lambda *_: self._draw())
        self._draw()

    def _on_hover(self, hover: bool) -> None:
        self._hover = hover
        self._draw()

    def _on_click(self, _e=None) -> None:
        try:
            self._var.set(not bool(self._var.get()))
        except tk.TclError:
            return
        if callable(self._command):
            self._command()
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        p = self._palette
        on = bool(self._var.get())
        h = self.H
        y0 = 3
        track = p.accent if on else _blend(p.surface, p.text, 0.22)
        round_rect(self, 1, y0, self.W - 1, y0 + h, h / 2, fill=track, outline=track)
        knob_r = h / 2 - 3
        cx = (self.W - 1 - knob_r - 3) if on else (1 + knob_r + 3)
        cy = y0 + h / 2
        self.create_oval(cx - knob_r, cy - knob_r, cx + knob_r, cy + knob_r,
                         fill="#ffffff" if on else p.text_dim, outline="")
        self.create_text(self.W + 10, self.H / 2 + 1, anchor="w", text=self._text,
                         fill=p.text if on else p.text_dim, font=self._font)

    def set_text(self, text: str) -> None:
        """换文案并重新量宽度。

        切界面语言时文案长短会变（「显示底部悬浮条（鼠标穿透）」→
        "Show bottom overlay (click-through)"），只换字不重量的话末尾会被画布裁掉。
        """
        if text == self._text:
            return
        self._text = text
        try:
            width = self._label_font.measure(text)
        except Exception:                       # noqa: BLE001
            width = len(text) * 9
        self.configure(width=self.W + 10 + width + 4)
        self._draw()

    def set_palette(self, palette: Palette, bg: str | None = None) -> None:
        self._palette = palette
        self._parent_bg = bg or palette.bg
        self.configure(bg=self._parent_bg)
        self._draw()


#: Tk 缩放的基准：96 dpi 屏上界面按 1.25（比 Tk 默认的 96/72 略小，版面是按它调的）。
BASE_TK_SCALING = 1.25


def ui_scaling(dpi: float) -> float:
    """按实测 DPI 算 Tk 缩放。

    以前写死 1.25：进程被系统声明成「高 DPI 感知」（或用户在兼容性里改过）时，
    屏幕 DPI 变成 144/192，界面却不跟着放大。现在按 实测 dpi / 96 等比放大；
    读不到或小于 96 的值一律当 96，96 dpi 下结果与以前完全一致。
    """
    try:
        value = float(dpi)
    except (TypeError, ValueError):
        return BASE_TK_SCALING
    if value != value or value < 96.0:          # NaN 或偏小
        value = 96.0
    return round(BASE_TK_SCALING * min(value, 384.0) / 96.0, 3)
