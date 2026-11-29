"""自绘窗口栏：去掉系统标题栏，换成跟界面同一套配色的顶栏。

真正的"去标题栏"交给 `winhost`：它保持顶层 HWND 不变，只用 WM_NCCALCSIZE
把非客户区吃掉。这一点是本模块的前提 —— 以前用 `overrideredirect` 切换，
Tk 每次都会重建窗口，最小化/最大化就会闪、任务栏图标会消失又出现。

所以这里只负责**界面**与**输入**：

- 顶栏、圆点、标题、三个按钮（自绘，配色跟随主题）
- 拖动：按下顶栏记录偏移，移动时 `SetWindowPos`（不碰 wm geometry，
  也就没有 after_idle 队列和同步改几何互相覆盖的问题）
- 缩放：四条边 + 四个角各放一条 6 px 热区，拖动时一次调用同时改位置与尺寸
- 最小化 / 最大化 / 还原：交给系统的 `ShowWindow`，窗口状态用 `IsZoomed` 现读，
  自己不记任何"我是不是最大化"的标志
"""

from __future__ import annotations

import logging
import os
import tkinter as tk

from .paths import asset_path
from .theme import Palette, _blend
from .winhost import Win32Window

log = logging.getLogger("chrome")

_TITLE_HEIGHT = 38
_RESIZE_EDGE = 6
_MIN_W = 1000          # 兜底值：读不到 root.minsize() 时用
_MIN_H = 760

_SPI_GETWORKAREA = 0x0030


def work_area(root) -> tuple[int, int, int, int]:
    """屏幕可用区域（去掉任务栏）。初始居中用；最大化由系统按当前显示器决定。"""
    try:
        import ctypes
        from ctypes import wintypes

        rect = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(_SPI_GETWORKAREA, 0,
                                                     ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    except Exception as exc:                    # noqa: BLE001
        log.info("取工作区失败，退回屏幕尺寸：%s", exc)
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


class WindowChrome:
    """顶栏 + 窗口行为。控件由 App 创建顺序决定位置：顶栏最先 pack，占最上面。"""

    def __init__(self, root: tk.Tk, palette: Palette, title: str,
                 on_close=None) -> None:
        self.root = root
        self.palette = palette
        self.on_close = on_close
        self.host = Win32Window(root)
        self._drag = None
        self._resize = None
        self._last_size = (0, 0)
        self._grip_after = None
        self._sync_after = None
        self._zoomed = False

        self.height = _TITLE_HEIGHT
        self.bar = tk.Frame(root, bg=palette.bg, height=self.height)
        self.bar.pack(fill="x", side="top")
        self.bar.pack_propagate(False)

        self.border = tk.Frame(self.bar, bg=palette.border, height=1)
        self.border.pack(side="bottom", fill="x")

        # 左上角就是应用图标本体：和 exe / 托盘 / README 同一张图，
        # 用户一眼能把「这个窗口」和任务栏里那个图标对上。
        self._logo_image: tk.PhotoImage | None = None
        self.logo: tk.Widget | None = None
        if not self._build_logo():
            self.dot = tk.Canvas(self.bar, width=14, height=14, bg=palette.bg,
                                 highlightthickness=0, bd=0)
            self.dot.pack(side="left", padx=(14, 8), pady=11)
            self._draw_dot()

        self.title = tk.Label(self.bar, text=title, bg=palette.bg, fg=palette.text_dim,
                              font=("TkDefaultFont", 10), anchor="w")
        self.title.pack(side="left")

        self.btn_close = self._button("×", self.close, danger=True)
        self.btn_max = self._button("□", self.toggle_maximize)
        self.btn_min = self._button("—", self.minimize)

        self._bind_drag(self.bar)
        for widget in (self.logo, self.title):
            if widget is not None:
                self._bind_drag(widget)

        try:
            width, height = root.minsize()          # App 已经设过，这里只读不写
            self._min_w = int(width) or _MIN_W
            self._min_h = int(height) or _MIN_H
        except Exception:                           # noqa: BLE001
            self._min_w, self._min_h = _MIN_W, _MIN_H

        self._build_resize_grips()
        # 只关心顶层窗口自己的尺寸变化：子控件的 <Configure> 会沿 bindtags 冒泡到
        # root，不过滤的话整界面每次布局都会重置手柄定时器（这就是以前"一顿一顿"）
        root.bind("<Configure>", self._on_root_configure, add="+")

        if self.host.attach((self._min_w, self._min_h)):
            log.info("自绘窗口栏启用（最小 %dx%d）", self._min_w, self._min_h)
        else:
            log.info("自绘窗口栏降级：窗口行为交给系统标题栏")
        root.after(50, lambda: self.place_grips(force=True))
        root.after(80, self._sync_state)

    # ---------- 外观 ----------
    def _build_logo(self) -> bool:
        """把 assets/lcsay.png 放进顶栏左侧。读不到图就返回 False（退回圆点）。"""
        try:
            path = asset_path("lcsay.png")
            if not path.is_file():
                return False
            self._logo_image = tk.PhotoImage(file=str(path))
            label = tk.Label(self.bar, image=self._logo_image, bd=0,
                             highlightthickness=0, bg=self.palette.bg)
            label.pack(side="left", padx=(12, 8), pady=4)
            self.logo = label
            return True
        except Exception as exc:                # noqa: BLE001
            log.info("顶栏图标加载失败，退回圆点：%s", exc)
            self._logo_image = None
            return False

    def _draw_dot(self) -> None:
        p = self.palette
        self.dot.delete("all")
        self.dot.create_oval(3, 3, 11, 11, fill=p.accent, outline="")

    def _button(self, text: str, command, danger: bool = False) -> tk.Label:
        p = self.palette
        label = tk.Label(self.bar, text=text, bg=p.bg, fg=p.text_dim,
                         font=("TkDefaultFont", 11), width=4, cursor="hand2")
        label.pack(side="right", fill="y")
        hover_bg = p.danger if danger else p.surface_alt
        hover_fg = "#ffffff" if danger else p.text
        label.bind("<Enter>", lambda _e: label.configure(bg=hover_bg, fg=hover_fg))
        label.bind("<Leave>", lambda _e: label.configure(bg=self.palette.bg,
                                                         fg=self.palette.text_dim))
        label.bind("<Button-1>", lambda _e: command())
        return label

    def apply_palette(self, palette: Palette) -> None:
        self.palette = palette
        self.bar.configure(bg=palette.bg)
        self.border.configure(bg=palette.border)
        if getattr(self, "logo", None) is not None:
            self.logo.configure(bg=palette.bg)
        else:
            self.dot.configure(bg=palette.bg)
        self.title.configure(bg=palette.bg, fg=palette.text_dim)
        for label in (self.btn_close, self.btn_max, self.btn_min):
            label.configure(bg=palette.bg, fg=palette.text_dim)
        for _name, grip in self._grips:
            try:
                grip.configure(bg=palette.bg)
            except tk.TclError:
                pass
        if getattr(self, "logo", None) is None:
            self._draw_dot()

    def set_title(self, text: str) -> None:
        self.title.configure(text=text)

    def destroy(self) -> None:
        self.host.detach()
        try:
            self.bar.destroy()
        except tk.TclError:
            pass

    # ---------- 拖动 ----------
    def _bind_drag(self, widget: tk.Misc) -> None:
        widget.bind("<Button-1>", self._drag_start)
        widget.bind("<B1-Motion>", self._drag_move)
        widget.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_drag", None))
        widget.bind("<Double-Button-1>", lambda _e: self.toggle_maximize())

    def _drag_start(self, event) -> None:
        if self.host.is_zoomed():
            # 最大化时按住标题栏拖动 = 还原到原尺寸并按鼠标比例跟随（Windows 行为）
            x, y = self.host.restore_for_drag(event.x_root, event.y_root)
            self.host.move(x, y)
            self._drag = (event.x_root - x, event.y_root - y)
            self._sync_now()
            return
        self._drag = (event.x_root - self.root.winfo_x(),
                      event.y_root - self.root.winfo_y())

    def _drag_move(self, event) -> None:
        if not self._drag:
            return
        dx, dy = self._drag
        self.host.move(event.x_root - dx, event.y_root - dy)

    # ---------- 按钮 ----------
    def minimize(self) -> None:
        """最小化到任务栏。窗口身份不变，任务栏按钮原地不动。"""
        self.host.minimize()

    def toggle_maximize(self) -> None:
        self.host.toggle_maximize()
        self._sync_now()          # 点按钮要立刻看到字形变化，别等节流

    def _sync_now(self) -> None:
        if self._sync_after is not None:
            try:
                self.root.after_cancel(self._sync_after)
            except Exception:                   # noqa: BLE001
                pass
            self._sync_after = None
        self._sync_state()

    def close(self) -> None:
        if callable(self.on_close):
            self.on_close()
        else:
            self.root.destroy()

    # ---------- 状态同步 ----------
    def _schedule_sync(self) -> None:
        if self._sync_after is not None:
            return
        self._sync_after = self.root.after(90, self._sync_state)

    def _sync_state(self) -> None:
        """按钮字形与窗口状态对齐。

        外部改状态（Win+↑、任务栏右键、Aero Snap）不会经过我们的按钮，
        所以每次尺寸变化后都现读 IsZoomed，不存自己的副本。
        """
        self._sync_after = None
        if not self.host.available:
            return
        zoomed = self.host.is_zoomed()
        if zoomed != self._zoomed:
            self._zoomed = zoomed
            try:
                self.btn_max.configure(text="❐" if zoomed else "□")
            except tk.TclError:
                return
            if zoomed:
                for _name, grip in self._grips:
                    try:
                        grip.place_forget()
                    except tk.TclError:
                        pass
            else:
                self.place_grips(force=True)
        if not zoomed:
            self.host.remember_size()

    # ---------- 边缘缩放 ----------
    def _build_resize_grips(self) -> None:
        """八条热区：四条边 + 四个角。

        它们只是"触发点"：按下后由本模块算新几何，再一次性 `set_bounds`。
        真正的窗口仍然是标准窗口，所以不用再自己维护边框样式。
        """
        cursors = {
            "n": "sb_v_double_arrow", "s": "sb_v_double_arrow",
            "e": "sb_h_double_arrow", "w": "sb_h_double_arrow",
            "ne": "size_ne_sw", "nw": "size_ne_sw",
            "se": "size_nw_se", "sw": "size_nw_se",
        }
        self._grips = []
        for name, cursor in cursors.items():
            grip = tk.Frame(self.root, bg=self.palette.bg, cursor=cursor)
            grip.bind("<Button-1>", lambda e, n=name: self._resize_start(e, n))
            grip.bind("<B1-Motion>", self._resize_move)
            grip.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_resize", None))
            self._grips.append((name, grip))

    def _on_root_configure(self, event) -> None:
        if event.widget is not self.root:       # 子控件冒泡上来的，忽略
            return
        self._schedule_grips()
        self._schedule_sync()

    def _schedule_grips(self) -> None:
        """尺寸变化后延迟 60 ms 再摆一次手柄（拖动尾部只摆一次，不每帧摆）。"""
        if self._grip_after is not None:
            try:
                self.root.after_cancel(self._grip_after)
            except Exception:                   # noqa: BLE001
                pass
        self._grip_after = self.root.after(60, self.place_grips)

    def place_grips(self, force: bool = False) -> None:
        self._grip_after = None
        if self.host.available and self.host.is_zoomed():
            return
        width, height = self.root.winfo_width(), self.root.winfo_height()
        if width <= 1 or height <= 1:
            return
        if not force and (width, height) == self._last_size:
            return
        self._last_size = (width, height)
        edge = _RESIZE_EDGE
        spots = {
            "n": (edge, 0, width - 2 * edge, edge),
            "s": (edge, height - edge, width - 2 * edge, edge),
            "w": (0, edge, edge, height - 2 * edge),
            "e": (width - edge, edge, edge, height - 2 * edge),
            "nw": (0, 0, edge, edge), "ne": (width - edge, 0, edge, edge),
            "sw": (0, height - edge, edge, edge),
            "se": (width - edge, height - edge, edge, edge),
        }
        for name, grip in self._grips:
            x, y, w, h = spots[name]
            grip.place(x=x, y=y, width=max(1, w), height=max(1, h))
            if force:
                grip.lift()

    def _resize_limits(self) -> tuple[int, int]:
        """缩放的下限。系统按窗口矩形比，Tk 按客户区比，差一圈边框。"""
        if self.host.available:
            tw, th = self.host.track_min_size()
            if tw > 0 and th > 0:
                return tw, th
        return self._min_w, self._min_h

    def _resize_start(self, event, name: str) -> None:
        if self.host.is_zoomed():
            self._resize = None
            return
        x, y, w, h = self.host.rect()
        self._resize = (name, event.x_root, event.y_root, w, h, x, y)

    def _resize_move(self, event) -> None:
        if not self._resize or self.host.is_zoomed():
            return
        name, x0, y0, w0, h0, wx, wy = self._resize
        dx, dy = event.x_root - x0, event.y_root - y0
        min_w, min_h = self._resize_limits()
        x, y, width, height = wx, wy, w0, h0
        if "e" in name:
            width = max(min_w, w0 + dx)
        if "w" in name:
            width = max(min_w, w0 - dx)
            x = wx + (w0 - width)
        if "s" in name:
            height = max(min_h, h0 + dy)
        if "n" in name:
            height = max(min_h, h0 - dy)
            y = wy + (h0 - height)
        if (x, y, width, height) == (wx, wy, w0, h0):
            return                              # 值没变就别碰窗口
        self.host.set_bounds(x, y, width, height)
