"""托盘与窗口显隐、关闭行为"""

from __future__ import annotations

import logging
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from .. import APP_TITLE
from ..engine import PHASE_RECORDING
from ..i18n import tr
from ..paths import asset_path
from .common import (
    button_label,
)

log = logging.getLogger("app")


class TrayMixin:
    """托盘与窗口显隐、关闭行为（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 托盘 ----------
    def _start_tray(self) -> None:
        """挂托盘图标。失败就静默降级：没有托盘程序照样能用，别让这个挡住启动。"""
        try:
            from ..tray import TrayIcon

            icon = asset_path("lcsay.ico")
            if not icon.is_file():        # 源码直跑：图标在仓库根的 assets/ 下
                icon = Path(__file__).resolve().parents[2] / "assets" / "lcsay.ico"
            self.tray = TrayIcon(
                tr(APP_TITLE),
                str(icon) if icon.is_file() else "",
                on_event=lambda action: self.events.put(("tray", {"action": action})),
                menu_provider=self._tray_menu_items,
            )
            if not self.tray.start():
                log.info("托盘没挂上（继续无托盘运行）")
                self.tray = None
        except Exception as exc:  # noqa: BLE001
            log.info("托盘不可用：%s", exc)
            self.tray = None

    def _tray_menu_items(self) -> list:
        """托盘右键菜单的内容。**在托盘线程里被调用**，所以只读快照、不碰 tkinter。"""
        snapshot = getattr(self, "_tray_snapshot", None) or {}
        return [
            ("show", snapshot.get("show") or "Show window"),
            ("toggle", snapshot.get("toggle") or "Start / Stop"),
            None,
            ("quit", snapshot.get("quit") or "Quit"),
        ]

    def _update_tray_snapshot(self) -> None:
        """每轮 _tick 刷一次菜单文案（换语言 / 开始停止后菜单跟着变）。"""
        recording = self.engine.phase == PHASE_RECORDING
        self._tray_snapshot = {
            "show": tr("显示窗口"),
            "toggle": button_label(self.settings.mode, recording),
            "quit": tr("退出"),
        }

    def _on_tray_event(self, action: str) -> None:
        if action == "show":
            self._show_window()
        elif action == "toggle":
            self._toggle()
        elif action == "quit":
            self.quit()

    def _mark_deactivated(self) -> None:
        """窗口过程里被调用：**只置一个标志位**，一个 tkinter 调用都不能有。

        从窗口过程里调 tkinter（哪怕只是 after_idle）会让 CPython 抛
        `Fatal Python error: PyEval_RestoreThread`，进程直接消失 —— 这就是
        「添加语言时切窗口闪退」的真身。真正的活儿交给 _tick（普通 Tk 上下文）。
        """
        self._pending_close_dropdowns = True

    def _close_dropdowns(self) -> None:
        """窗口失去激活时，把展开的下拉列表收起来。

        ttk 的弹出列表是独立的 Toplevel：切到别的窗口后 Tk 有时会把它留在那儿，
        再切回来整块要重绘一遍 —— 表现就是「点开下拉框、切窗口、回来闪一下」。
        主动 unpost 掉，留下的是一个干净状态。
        """
        stack = [self.root]
        while stack:
            node = stack.pop()
            try:
                stack.extend(node.winfo_children())
            except Exception:                   # noqa: BLE001
                continue
            if isinstance(node, ttk.Combobox):
                try:
                    self.root.tk.call("ttk::combobox::Unpost", str(node))
                except Exception:               # noqa: BLE001
                    pass

    def _show_window(self) -> None:
        """托盘左键 / 菜单「显示窗口」：从托盘、最小化、被挡住三种状态都叫得回来。

        只靠 Tk 的 deiconify 是不够的：它改的是 Tk 自己记的 state，窗口真被系统
        最小化（或者被 withdraw 收进托盘）时，这一步什么都不做 —— 这就是以前
        「最小化之后托盘点了没反应」。所以先让 Tk 记账，再让 Win32 把 HWND
        真的还原并提到最前面。
        """
        if self._closing:
            return
        try:
            self.root.deiconify()
        except tk.TclError:
            pass
        host = getattr(getattr(self, "chrome", None), "host", None)
        if host is not None:
            try:
                host.show()
            except Exception as exc:            # noqa: BLE001
                log.info("Win32 还原窗口失败：%s", exc)
        try:
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass

    def _minimize_to_tray(self) -> None:
        """「仅关闭窗口」：收进托盘，程序继续在后台跑。

        没有托盘（被安全软件拦、资源管理器没起来）时退化成最小化到任务栏 ——
        否则窗口一藏，用户就再也找不到这个程序了。
        """
        if self.tray is not None:
            try:
                self.root.withdraw()
            except tk.TclError:
                pass
            self.status_label.configure(
                text=tr("已收进托盘，右键托盘图标可以退出"))
        else:
            try:
                self.chrome.minimize()
            except Exception as exc:            # noqa: BLE001
                log.info("最小化失败：%s", exc)
            self.status_label.configure(
                text=tr("已最小化到任务栏（托盘不可用）"))

    def _on_close_click(self) -> None:
        """窗口右上角 ✕ / 系统关闭：问一次要退出还是只收进托盘。"""
        if self._closing:
            return
        if getattr(self, "host", None) is not None and self.host.is_open():
            return          # 已经有一个浮层了（比如正在问别的），别叠第二个
        def done(choice) -> None:
            if choice == "quit":
                self.quit()
            elif choice == "background":
                self._minimize_to_tray()

        self._choice_dialog(
            "要退出 LCSAY 吗？",
            "「后台运行」会把窗口收进系统托盘，识别与翻译照常工作；"
            "「最小化」同样不会退出程序。",
            [("退出程序", "quit", "primary"),
             ("后台运行", "background", "secondary"),
             ("取消", "cancel", "ghost")],
            on_done=done,
        )
