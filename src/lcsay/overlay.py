"""桌面悬浮条：屏幕底部一条小胶囊，显示实时字幕与输入电平。

设计目标就两个字：**不碍事**。
- 单行：`● [已确认]还在猜            ▁▃▅`，没有第二行、没有标题栏
- 圆角：窗口用 `-transparentcolor` 把角落抠掉，看起来是胶囊而不是方块
- 鼠标穿透：`WS_EX_TRANSPARENT`，点不到，不挡游戏
- 主题/尺寸/透明度全部来自配置，跟主界面同一套调色板

它必须是主窗口的 **Toplevel**（不是第二个 Tk 实例）：一个进程只能有一个 mainloop，
第二个 `tk.Tk()` 会和主窗口抢事件循环，打包后尤其容易卡死。
"""

from __future__ import annotations

import ctypes
import tkinter as tk
from tkinter import font as tkfont

from .i18n import tr
from .theme import BASE_FONT as _UI_FONT
from .theme import DARK, Palette, _blend, round_rect

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080

# 透明键色：只用来抠掉四个角，正常配色不会用到
KEY_COLOR = "#ff00fe"

# 尺寸档：宽、高、字幕字号、内边距、电平条宽
SIZES = {
    "small": {"w": 380, "h": 30, "font": 11, "pad": 11, "meter": 64},
    "medium": {"w": 480, "h": 34, "font": 12, "pad": 13, "meter": 82},
    "large": {"w": 620, "h": 40, "font": 13, "pad": 16, "meter": 104},
}
SIZE_LABELS = {"small": "小", "medium": "中", "large": "大"}


class OverlayBar:
    """底部悬浮胶囊。所有更新都必须在 Tk 主线程里调（由 app 的 tick 驱动）。"""

    def __init__(self, root: tk.Tk, palette: Palette = DARK, size: str = "medium",
                 opacity: float = 0.92, gap: int = 64,
                 on_open_settings=None, on_disable=None) -> None:
        self.palette = palette
        self.size = size if size in SIZES else "medium"
        self.opacity = max(0.3, min(1.0, float(opacity)))
        self.gap = int(gap)

        self._visible = False
        self._transparent = True   # 截图/录屏时可以整体关掉键色
        self._caption = ("", "")
        self._status = "监听中"      # msgid；绘制时才 tr
        self._level = 0.0
        # 右键菜单的两个动作（由 App 注入）；没注入时菜单只保留「隐藏这一条」
        self._on_open_settings = on_open_settings
        self._on_disable = on_disable
        self._meter_item = None      # 电平条图元：只 coords 更新，不整窗重画
        self._meter_box = (0.0, 0.0, 0.0, 0.0, 0.0)
        self._rgn_size = (0, 0)      # 已经裁过的尺寸，SetWindowRgn 不必每帧调
        self._clickthrough = False   # 样式打一次就够
        self._grip_ready = False
        self._win_ready = False     # 键色 / 透明度只要打一次
        self._last_place = None

        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=KEY_COLOR)
        self.canvas = tk.Canvas(self.win, bg=KEY_COLOR, highlightthickness=0, bd=0)
        self.canvas.pack()
        self._apply_geometry()
        self.win.bind("<Button-1>", lambda _e: None)

        # 热区：整条胶囊是 WS_EX_TRANSPARENT（鼠标穿透，不挡游戏），所以 Tk
        # 收不到任何点击。这里在右端贴一个 20 px 的小窗口，**不设穿透**，
        # 专门用来接右键 —— 只占这一小块，其余照旧穿透。
        self.GRIP_W = 20
        self.grip = tk.Toplevel(root)
        self.grip.withdraw()
        self.grip.overrideredirect(True)
        self.grip.attributes("-topmost", True)
        self.grip.configure(bg=KEY_COLOR)
        self.grip_canvas = tk.Canvas(self.grip, bg=KEY_COLOR, highlightthickness=0, bd=0,
                                     width=self.GRIP_W, height=self.height)
        self.grip_canvas.pack()
        for seq in ("<Button-1>", "<Button-3>"):
            self.grip_canvas.bind(seq, self._popup_menu)
            self.grip.bind(seq, self._popup_menu)

    # ---------- 配置 ----------
    def _spec(self) -> dict:
        return SIZES[self.size]

    def _apply_geometry(self) -> None:
        spec = self._spec()
        self.width = int(spec["w"])
        self.height = int(spec["h"])
        self.canvas.configure(width=self.width, height=self.height)
        self.win.geometry(f"{self.width}x{self.height}")
        caption_size = int(spec["font"])
        status_size = max(8, caption_size - 1)
        if getattr(self, "_caption_font", None) is None:
            self._caption_font = tkfont.Font(family=_UI_FONT, size=caption_size)
            self._status_font = tkfont.Font(family=_UI_FONT, size=status_size)
        else:                                   # 复用，别每次换尺寸都建新字体
            self._caption_font.configure(size=caption_size)
            self._status_font.configure(size=status_size)
        self._last_place = None
        grip = getattr(self, "grip", None)
        if grip is not None:
            grip.geometry(f"{self.GRIP_W}x{self.height}")
            self.grip_canvas.configure(width=self.GRIP_W, height=self.height)
            self._draw_grip()
        self._apply_round_region()

    def configure_style(self, palette: Palette | None = None, size: str | None = None,
                        opacity: float | None = None, gap: int | None = None) -> None:
        """换主题 / 换尺寸 / 换透明度。运行中调用会立刻重绘。"""
        if palette is not None:
            self.palette = palette
        if size is not None and size in SIZES and size != self.size:
            self.size = size
            self._apply_geometry()
        if opacity is not None:
            self.opacity = max(0.3, min(1.0, float(opacity)))
            for window in (self.win, getattr(self, "grip", None)):
                if window is None:
                    continue
                try:
                    window.attributes("-alpha", self.opacity)
                except tk.TclError:
                    pass
        if gap is not None:
            self.gap = int(gap)
        self._redraw()

    # ---------- 位置 / 显隐 ----------
    def _place(self) -> None:
        screen_w = self.win.winfo_screenwidth()
        screen_h = self.win.winfo_screenheight()
        x = (screen_w - self.width) // 2
        y = screen_h - self.height - self.gap
        # 热区贴胶囊右端（往里缩 2 px，别贴到圆角外面）
        gx = x + self.width - self.GRIP_W - 2
        spot = (self.width, self.height, x, y, gx)
        if spot == self._last_place and self._visible:
            return                          # 位置没变就别再 SetWindowPos 一次
        self._last_place = spot
        self.win.geometry(f"{self.width}x{self.height}+{x}+{y}")
        self.grip.geometry(f"{self.GRIP_W}x{self.height}+{gx}+{y}")

    def _apply_round_region(self, force: bool = False) -> None:
        """把窗口本身裁成圆角（SetWindowRgn）。

        以前只靠 `-transparentcolor` 抠角：那是「把键色像素变透明」，
        窗口形状还是方的 —— 换背景色、录屏、或哪天键色失效，看起来就是方块。
        这里直接裁窗口区域，屏上是真圆角，GDI 抓图也一致。
        """
        size = (int(self.width), int(self.height))
        if not force and size == self._rgn_size:
            return                          # 尺寸没变，重设区域就是白重绘一次
        self._rgn_size = size
        try:
            user32 = ctypes.windll.user32
            gdi32 = ctypes.windll.gdi32
            hwnd = self._toplevel_hwnd()
            width = int(self.width)
            height = int(self.height)
            radius = max(2, min(height, height // 2))     # 胶囊：半径 = 半个高度
            # +1：RoundRect 的右/下边界是不含的
            region = gdi32.CreateRoundRectRgn(0, 0, width + 1, height + 1, radius, radius)
            if not region:
                return
            # 成功后区域归系统管，不能再 DeleteObject
            if not user32.SetWindowRgn(hwnd, region, True):
                gdi32.DeleteObject(region)
        except Exception:
            pass

    def _toplevel_hwnd(self) -> int:
        """Tk 的 winfo_id 是内部子窗口，样式要打在真正的顶层窗口上。

        以前只 GetParent 一次，碰上 Tk 多包一层的时候就把 WS_EX_TRANSPARENT
        打到了子窗口 —— 结果是「看起来穿透了、其实还能点到」。所以一路往上找到顶。
        """
        try:
            user32 = ctypes.windll.user32
            hwnd = self.win.winfo_id()
            for _ in range(6):
                parent = user32.GetParent(hwnd)
                if not parent:
                    break
                hwnd = parent
            return hwnd
        except Exception:
            return self.win.winfo_id()

    def _make_clickthrough(self) -> None:
        if self._clickthrough:
            return
        try:
            user32 = ctypes.windll.user32
            hwnd = self._toplevel_hwnd()
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(
                hwnd, GWL_EXSTYLE,
                style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW,
            )
            self._clickthrough = True
        except Exception:
            pass

    def set_transparent(self, enabled: bool = True, backdrop: str = "#3b4148") -> None:
        """开关圆角透明（截图/录屏工具抓不到分层窗口，关掉才拍得到）。

        注意：关掉之后四个角露出的是 canvas 底色，所以给一个中性的 backdrop。
        """
        # 每个属性单独 try：`-transparentcolor ""` 在部分 Tk 上会抛 TclError，
        # 放进同一个 try 里就会把后面的 bg / alpha 一起吞掉 —— 结果是「关掉了透明」
        # 其实键色还开着，截出来的图整片空白。
        def _set(attribute: str, value) -> None:
            try:
                self.win.attributes(attribute, value)
            except tk.TclError:
                pass

        self._transparent = bool(enabled)
        if enabled:
            try:
                self.win.configure(bg=KEY_COLOR)
                self.canvas.configure(bg=KEY_COLOR)
            except tk.TclError:
                pass
            _set("-transparentcolor", KEY_COLOR)
        else:
            _set("-transparentcolor", "")
            try:
                self.win.configure(bg=backdrop)
                self.canvas.configure(bg=backdrop)
            except tk.TclError:
                pass
        _set("-alpha", self.opacity if enabled else 1.0)
        self._redraw()

    def show(self, text: str | None = None) -> None:
        if text is not None:
            self._status = text
        if not self._visible:
            self._place()
            # 只在这里恢复透明：截图模式已经 set_transparent(False) 时要保持关着，
            # 否则每次 show() 都把键色又打开，抓出来的图一片空白。
            if self._transparent and not self._win_ready:
                try:
                    self.win.attributes("-transparentcolor", KEY_COLOR)
                except tk.TclError:
                    pass
                try:
                    self.win.attributes("-alpha", self.opacity)
                except tk.TclError:
                    pass
            self._win_ready = True
            self.win.deiconify()
            # 这里以前有一次 update_idletasks()：它在 tick 中途把 idle 队列跑掉，
            # 会把别的窗口挂着的几何变更提前执行。重建界面时那一下最明显。
            self._apply_round_region()
            self.win.attributes("-topmost", True)
            self._make_clickthrough()
            self._show_grip()
            self._visible = True
            self._redraw()

    def hide(self) -> None:
        if self._visible:
            self.win.withdraw()
            try:
                self.grip.withdraw()
            except tk.TclError:
                pass
            self._visible = False
        self._caption = ("", "")
        self._level = 0.0

    @property
    def visible(self) -> bool:
        return self._visible

    # ---------- 内容 ----------
    def set_text(self, text: str) -> None:
        self._status = text or ""
        self._redraw()

    def set_level(self, ratio: float) -> None:
        ratio = max(0.0, min(1.0, float(ratio)))
        if abs(ratio - self._level) < 0.02:
            return
        self._level = ratio
        self._draw_meter()

    def set_caption(self, stable: str, tentative: str = "") -> None:
        stable = (stable or "").strip()
        tentative = (tentative or "").strip()
        if (stable, tentative) == self._caption:
            return
        self._caption = (stable, tentative)
        if not self._visible:
            self.show()
        else:
            self._redraw()

    def clear_caption(self) -> None:
        self._caption = ("", "")
        self._redraw()

    # ---------- 绘制 ----------
    def _redraw(self) -> None:
        if not self._visible:
            return
        p = self.palette
        spec = self._spec()
        self.canvas.delete("all")
        self._meter_item = None             # delete("all") 之后旧图元失效

        # 胶囊底 + 一圈细边（透明键只在四个角上露出来）
        round_rect(self.canvas, 0.5, 0.5, self.width - 0.5, self.height - 0.5,
                   self.height / 2, fill=p.surface, outline=p.border, width=1)

        pad = int(spec["pad"])
        cy = self.height / 2

        meter_w = int(spec["meter"])
        meter_h = max(4, self.height // 6)
        meter_x0 = self.width - pad - meter_w
        meter_y0 = cy - meter_h / 2
        meter_y1 = cy + meter_h / 2

        # 小圆点：有输入电平就是 accent，安静时是灰
        speaking = self._level > 0.03
        dot_r = max(3, self.height // 10)
        dot_cx = pad + dot_r
        self.canvas.create_oval(dot_cx - dot_r, cy - dot_r, dot_cx + dot_r, cy + dot_r,
                                fill=p.accent if speaking else p.text_dim, outline="")

        # 字幕区
        text_x0 = dot_cx + dot_r + 9
        text_x1 = meter_x0 - 10
        stable, tentative = self._caption
        if stable or tentative:
            self._draw_caption(text_x0, text_x1, cy, stable, tentative)
        else:

            self.canvas.create_text(text_x0, cy, anchor="w", text=tr(self._status or ""),
                                    fill=p.text_dim, font=self._status_font)

        # 电平条
        track = _blend(p.surface, p.text, 0.16)
        round_rect(self.canvas, meter_x0, meter_y0, meter_x0 + meter_w, meter_y1,
                   meter_h / 2, fill=track, outline=track)
        self._meter_box = (meter_x0, meter_y0, meter_y1, meter_w, meter_h)
        self._draw_meter()

    def _draw_meter(self) -> None:
        """只改电平条这一个图元。

        `_redraw` 会 `delete("all")` 重画整条胶囊。电平每个 tick（80 ms）都变，
        以前每次走全量重画，分层窗口就跟着整窗重合成 —— 看起来一直在闪。
        圆头细线跟原来的圆角矩形等价，但更新只需要一次 `coords`。
        """
        if not self._visible:
            return
        x0, y0, y1, meter_w, meter_h = self._meter_box
        cy = (y0 + y1) / 2
        if self._level <= 0.01:
            if self._meter_item is not None:
                self.canvas.itemconfigure(self._meter_item, state="hidden")
            return
        end = x0 + max(meter_h, meter_w * self._level)
        color = self.palette.danger if self._level > 0.9 else self.palette.accent
        if self._meter_item is None:
            self._meter_item = self.canvas.create_line(
                x0, cy, end, cy, width=meter_h, fill=color, capstyle="round")
        else:
            self.canvas.coords(self._meter_item, x0, cy, end, cy)
            self.canvas.itemconfigure(self._meter_item, fill=color,
                                      width=meter_h, state="normal")

    def _draw_caption(self, x0: float, x1: float, cy: float,
                      stable: str, tentative: str) -> None:
        """一行画出「已确认 + 还在猜」，装不下时先丢猜测的尾巴，再丢确认部分的头。"""
        p = self.palette
        font = self._caption_font
        avail = max(24, x1 - x0)
        prefix = ""

        while True:
            stable_w = font.measure(stable)
            tent_w = font.measure(tentative)
            if stable_w + tent_w + font.measure(prefix) <= avail:
                break
            if tentative:
                tentative = tentative[:-1]
                continue
            if stable:
                stable = stable[1:]
                prefix = "…"
                continue
            break

        self.canvas.create_text(x0, cy, anchor="w", text=prefix + stable,
                                fill=p.text, font=font)
        self.canvas.create_text(x0 + font.measure(prefix + stable), cy, anchor="w",
                                text=tentative, fill=p.text_dim, font=font)

    # ---------- 热区与右键菜单 ----------

    def _draw_grip(self) -> None:
        """热区里画三个点，提示「这里能点」。"""
        c = self.grip_canvas
        c.delete("all")
        p = self.palette
        cy = self.height / 2
        cx = self.GRIP_W / 2
        r = max(1.2, self.height / 26)
        for dx in (-r * 3, 0, r * 3):
            c.create_oval(cx + dx - r, cy - r, cx + dx + r, cy + r,
                          fill=p.text_dim, outline="")

    def _show_grip(self) -> None:
        if not self._grip_ready:
            # 键色 / 透明度 / 工具窗口样式只需要打一次：每句都重设等于每句都
            # 重建一遍分层窗口表面，右端那 20 px 就会一闪。
            try:
                self.grip.configure(bg=KEY_COLOR)
                self.grip.attributes("-transparentcolor", KEY_COLOR)
                self.grip.attributes("-alpha", self.opacity)
                self.grip.attributes("-topmost", True)
            except tk.TclError:
                pass
            self._toolwindow(self.grip)
            self._grip_ready = True
        self.grip.deiconify()
        try:
            self.grip.attributes("-topmost", True)
        except tk.TclError:
            pass
        self._draw_grip()

    def _toolwindow(self, win: tk.Toplevel) -> None:
        """只留 WS_EX_TOOLWINDOW（不进任务栏、不抢焦点），**不设穿透**。"""
        try:
            user32 = ctypes.windll.user32
            hwnd = win.winfo_id()
            for _ in range(6):
                parent = user32.GetParent(hwnd)
                if not parent:
                    break
                hwnd = parent
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_TOOLWINDOW)
        except Exception:
            pass

    def popup_menu(self, event=None) -> None:
        """右键（或左键点热区）：打开设置 / 关闭悬浮栏。

        关闭只改显示开关 —— 录音、识别、翻译、chatbox、TTS 一概不动。
        """
        menu = tk.Menu(self.grip, tearoff=0)
        if self._on_open_settings is not None:
            menu.add_command(label=tr("打开设置…"), command=self._on_open_settings)
            menu.add_separator()
        menu.add_command(label=tr("关闭悬浮栏（不影响录音与发送）"), command=self._disable)
        menu.add_command(label=tr("隐藏这一条（下次说话再出来）"), command=self.hide)
        try:
            x = event.x_root if event is not None else self.grip.winfo_rootx()
            y = event.y_root if event is not None else self.grip.winfo_rooty()
            menu.tk_popup(x, y)
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass

    def _popup_menu(self, event=None) -> None:
        self.popup_menu(event)

    def _disable(self) -> None:
        """「关闭悬浮栏」：把状态交回 App（它负责写配置），然后自己缩下去。"""
        if self._on_disable is not None:
            self._on_disable()
        self.hide()

    # ---------- 生命周期 ----------
    def destroy(self) -> None:
        for win in (getattr(self, "grip", None), self.win):
            try:
                if win is not None:
                    win.destroy()
            except Exception:
                pass
