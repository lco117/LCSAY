"""自绘窗口栏：去掉系统标题栏，换成跟界面同一套配色的顶栏。

做法是 `root.overrideredirect(True)` + 用 Win32 补回被 Tk 丢掉的能力：

- 任务栏/Alt+Tab：给窗口加 `WS_EX_APPWINDOW`、去掉 `WS_EX_TOOLWINDOW`。
- 最小化/最大化：`ShowWindow(SW_MINIMIZE / SW_MAXIMIZE / SW_RESTORE)`。
  overrideredirect 只是让 Tk 不再画标题栏，窗口本身仍是标准窗口，这两个照样有效。
- 拖动：顶栏上按下记录偏移，移动时改 `wm geometry`。
- 缩放：四条边 + 四个角各放一条 6 px 的不可见热区，拖动时改几何尺寸并夹到最小尺寸。

为什么不用系统标题栏 + DWM 深色：深色只能改颜色，改不了高度、字体、图标与按钮间距，
也没法跟界面的卡片风格对齐；既然要"自己的样式"就一次做整套。
"""

from __future__ import annotations

import logging
import os
import tkinter as tk

from .theme import Palette, _blend

log = logging.getLogger("chrome")

_TITLE_HEIGHT = 38
_RESIZE_EDGE = 6
_MIN_W = 1000          # 兜底值：读不到 root.minsize() 时用
_MIN_H = 760

# Win32
_GWL_EXSTYLE = -20
_WS_EX_APPWINDOW = 0x00040000
_WS_EX_TOOLWINDOW = 0x00000080
_SW_MINIMIZE = 6
_SW_RESTORE = 9
_SPI_GETWORKAREA = 0x0030


def work_area(root) -> tuple[int, int, int, int]:
    """屏幕可用区域（去掉任务栏）。最大化按这个走，别铺满整块屏幕。"""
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


def _hwnd(root: tk.Misc) -> int:
    try:
        import ctypes

        return ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
    except Exception:                           # noqa: BLE001
        return 0


def _show_window(hwnd: int, command: int) -> None:
    if not hwnd:
        return
    try:
        import ctypes

        ctypes.windll.user32.ShowWindow(hwnd, command)
    except Exception as exc:                    # noqa: BLE001
        log.info("ShowWindow(%s) 失败：%s", command, exc)


class WindowChrome:
    """顶栏 + 窗口行为。控件由 App 创建顺序决定位置：顶栏最先 pack，占最上面。"""

    def __init__(self, root: tk.Tk, palette: Palette, title: str,
                 on_close=None) -> None:
        self.root = root
        self.palette = palette
        self.on_close = on_close
        self._drag = None
        self._resize = None
        self._maximized = False
        self._restore_geo = "1120x880"
        self._last_size = (0, 0)
        self._pending_grips = False
        self._grip_after = None
        self._pending_geo = ""
        self._geo_scheduled = False

        self.height = _TITLE_HEIGHT
        self.bar = tk.Frame(root, bg=palette.bg, height=self.height)
        self.bar.pack(fill="x", side="top")
        self.bar.pack_propagate(False)

        self.border = tk.Frame(self.bar, bg=palette.border, height=1)
        self.border.pack(side="bottom", fill="x")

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

        self.bar.bind("<Button-1>", self._drag_start)
        self.bar.bind("<B1-Motion>", self._drag_move)
        self.bar.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_drag", None))
        self.bar.bind("<Double-Button-1>", lambda _e: self.toggle_maximize())
        for widget in (self.dot, self.title):
            widget.bind("<Button-1>", self._drag_start)
            widget.bind("<B1-Motion>", self._drag_move)
            widget.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_drag", None))
            widget.bind("<Double-Button-1>", lambda _e: self.toggle_maximize())

        try:
            width, height = root.minsize()          # App 已经设过，这里只读不写
            self._min_w = int(width) or _MIN_W
            self._min_h = int(height) or _MIN_H
        except Exception:                           # noqa: BLE001
            self._min_w, self._min_h = _MIN_W, _MIN_H
        self._apply_borderless()
        self._build_resize_grips()
        log.info("自绘窗口栏启用（最小 %dx%d）", self._min_w, self._min_h)

    # ---------- 外观 ----------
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
        self.dot.configure(bg=palette.bg)
        self.title.configure(bg=palette.bg, fg=palette.text_dim)
        for label in (self.btn_close, self.btn_max, self.btn_min):
            label.configure(bg=palette.bg, fg=palette.text_dim)
        self._draw_dot()

    def set_title(self, text: str) -> None:
        self.title.configure(text=text)

    def destroy(self) -> None:
        for widget in (self.bar,):
            try:
                widget.destroy()
            except tk.TclError:
                pass

    # ---------- 窗口行为 ----------
    def _apply_borderless(self) -> None:
        root = self.root
        root.overrideredirect(True)
        if not root.winfo_ismapped():
            root.update_idletasks()
        hwnd = _hwnd(root)
        if not hwnd or os.name != "nt":
            return
        try:
            import ctypes

            user32 = ctypes.windll.user32
            user32.GetWindowLongW.restype = ctypes.c_long
            style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            style = (style | _WS_EX_APPWINDOW) & ~_WS_EX_TOOLWINDOW
            user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, style)
        except Exception as exc:                # noqa: BLE001
            log.info("设置扩展窗口样式失败：%s", exc)

    def _apply_geometry(self, geometry: str) -> None:
        """把几何变更合并到 idle：拖动/缩放时一帧只真正 set 一次。"""
        self._pending_geo = geometry
        if self._geo_scheduled:
            return
        self._geo_scheduled = True
        self.root.after_idle(self._flush_geometry)

    def _flush_geometry(self) -> None:
        self._geo_scheduled = False
        geometry, self._pending_geo = self._pending_geo, ""
        if geometry:
            try:
                self.root.geometry(geometry)
            except tk.TclError:
                pass

    def _drag_start(self, event) -> None:
        if self._maximized:
            return
        self._drag = (event.x_root - self.root.winfo_x(),
                      event.y_root - self.root.winfo_y())

    def _drag_move(self, event) -> None:
        if not self._drag:
            return
        dx, dy = self._drag
        self._apply_geometry(f"+{event.x_root - dx}+{event.y_root - dy}")

    def minimize(self) -> None:
        """最小化到任务栏。

        overrideredirect 的窗口直接 ShowWindow(SW_MINIMIZE) 会变成 iconic + 不可见，
        但任务栏里点不回来 —— 用户看到的就是"点最小化程序没了"。标准做法是临时关掉
        overrideredirect 再 iconify，恢复（<Map>）时重新打开。
        """
        root = self.root
        try:
            root.overrideredirect(False)
            root.iconify()
            root.bind("<Map>", self._on_restore_from_icon, add="+")
        except Exception as exc:                # noqa: BLE001
            log.info("最小化失败：%s", exc)

    def _on_restore_from_icon(self, _event=None) -> None:
        root = self.root
        if root.state() != "normal":
            return
        try:
            root.unbind("<Map>")
        except Exception:                       # noqa: BLE001
            pass
        self._apply_borderless()                # 重新置 overrideredirect + WS_EX_APPWINDOW
        self.place_grips(force=True)

    def toggle_maximize(self) -> None:
        """自己算工作区设几何。

        不用 Win32 的 SW_MAXIMIZE：它对 overrideredirect 的窗口会把窗口铺成
        `zoomed` 并盖住任务栏，而且会引发几十次 Configure 重排（界面会明显闪一下）。
        这里只改一次 wm geometry，重排只有一轮。
        """
        if self._maximized:
            self.root.geometry(self._restore_geo)
            self._maximized = False
            self.btn_max.configure(text="□")
            return
        self._restore_geo = self.root.geometry()
        x, y, width, height = work_area(self.root)
        self._apply_geometry(f"{width}x{height}+{x}+{y}")
        self._maximized = True
        self.btn_max.configure(text="❐")

    def close(self) -> None:
        if callable(self.on_close):
            self.on_close()
        else:
            self.root.destroy()

    # ---------- 边缘缩放 ----------
    def _build_resize_grips(self) -> None:
        """八条热区：四条边 + 四个角，拖动时改几何尺寸。

        注意 lift() 只在建完后做一次：如果每次 <Configure> 都 lift，会让整窗反复
        重排/重绘 —— 最大化时看到的就是"屏幕闪一下、字体像重新排过"。
        """
        root = self.root
        self._grips = []
        cursors = {
            "n": "sb_v_double_arrow", "s": "sb_v_double_arrow",
            "e": "sb_h_double_arrow", "w": "sb_h_double_arrow",
            "ne": "size_ne_sw", "nw": "size_ne_sw",
            "se": "size_nw_se", "sw": "size_nw_se",
        }
        for name, cursor in cursors.items():
            grip = tk.Frame(root, bg=self.palette.bg, cursor=cursor)
            grip.bind("<Button-1>", lambda e, n=name: self._resize_start(e, n))
            grip.bind("<B1-Motion>", self._resize_move)
            grip.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_resize", None))
            self._grips.append((name, grip))

        root.bind("<Configure>", self._schedule_grips, add="+")
        root.after(50, lambda: self.place_grips(force=True))

    def _schedule_grips(self, _event=None) -> None:
        """尺寸变化后延迟 60 ms 再摆一次手柄。

        拖拽/最大化时 Tk 会连着报好几次尺寸，每报一次都摆 8 个手柄 + 触发重绘，
        界面就会一顿一顿的。这里改成"最后一次变动之后才摆"，只摆一次。
        """
        if self._grip_after is not None:
            try:
                self.root.after_cancel(self._grip_after)
            except Exception:                   # noqa: BLE001
                pass
        self._grip_after = self.root.after(60, self.place_grips)

    def place_grips(self, force: bool = False) -> None:
        self._pending_grips = False
        self._grip_after = None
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

    def _resize_start(self, event, name: str) -> None:
        self._resize = (name, event.x_root, event.y_root,
                        self.root.winfo_width(), self.root.winfo_height(),
                        self.root.winfo_x(), self.root.winfo_y())

    def _resize_move(self, event) -> None:
        if not self._resize or self._maximized:
            return
        name, x0, y0, w0, h0, wx, wy = self._resize
        dx, dy = event.x_root - x0, event.y_root - y0
        x, y, width, height = wx, wy, w0, h0
        if "e" in name:
            width = max(self._min_w, w0 + dx)
        if "w" in name:
            width = max(self._min_w, w0 - dx)
            x = wx + (w0 - width)
        if "s" in name:
            height = max(self._min_h, h0 + dy)
        if "n" in name:
            height = max(self._min_h, h0 - dy)
            y = wy + (h0 - height)
        self.root.geometry(f"{width}x{height}+{x}+{y}")
