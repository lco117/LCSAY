"""系统托盘与关闭行为。

用 QSystemTrayIcon：菜单跑在主线程里，不用自己维护消息线程。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from .. import APP_TITLE
from ..engine import PHASE_RECORDING
from ..i18n import tr
from ..paths import asset_path
from ..ui_common import button_label
from .context import AppContext
from .main_window import MainWindow

log = logging.getLogger("ui.tray")


def _icon_path() -> Path:
    path = asset_path("lcsay.ico")
    if not path.is_file():                      # 源码直跑：图标在仓库根的 assets/ 下
        path = Path(__file__).resolve().parents[3] / "assets" / "lcsay.ico"
    return path


class TrayController(QObject):
    """托盘图标 + 点 × 时的「退出 / 后台运行 / 取消」。

    托盘挂不上（被安全软件拦、资源管理器没起来）就静默降级：`icon` 为 None，
    「后台运行」退化成最小化到任务栏，否则窗口一藏用户就再也找不到这个程序了。
    """

    def __init__(self, ctx: AppContext, window: MainWindow, show_window: Callable[[], None],
                 quit_app: Callable[[], None], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.window = window
        self._show_window = show_window
        self._quit = quit_app
        self.icon: QSystemTrayIcon | None = None
        self.menu: QMenu | None = None
        self.scene_menu: QMenu | None = None
        self.actions: dict[str, QAction] = {}
        window.close_requested.connect(self.ask_close)
        ctx.rebuild_requested.connect(self.refresh_labels)

    # ---------- 托盘 ----------
    def start(self) -> bool:
        if self.icon is not None:
            return True
        if not QSystemTrayIcon.isSystemTrayAvailable():
            log.info("托盘没挂上（继续无托盘运行）")
            return False
        path = _icon_path()
        image = QIcon(str(path)) if path.is_file() else self.window.windowIcon()
        icon = QSystemTrayIcon(image, self)
        menu = QMenu()
        for key, handler in (("show", self._show_window), ("toggle", self._toggle),
                             ("type", lambda: self._post("quick_input")),
                             ("dictation", lambda: self._post("dictation_toggle")),
                             ("speaker", lambda: self._post("toggle_speaker")),
                             ("tts", lambda: self._post("tts_toggle")),
                             ("pet", self._toggle_pet), ("quit", self._quit)):
            if key == "quit":
                menu.addSeparator()
            action = menu.addAction("")
            action.triggered.connect(lambda _c=False, h=handler: h())
            self.actions[key] = action
        for key in ("dictation", "speaker", "tts", "pet"):
            self.actions[key].setCheckable(True)
        self.scene_menu = QMenu(menu)
        menu.insertMenu(self.actions["pet"], self.scene_menu)
        menu.aboutToShow.connect(self.refresh_labels)
        icon.setContextMenu(menu)
        icon.activated.connect(self._on_activated)
        self.icon, self.menu = icon, menu
        self.refresh_labels()
        icon.show()
        return True

    def stop(self) -> None:
        icon, self.icon = self.icon, None
        if icon is not None:
            icon.hide()
            icon.deleteLater()
        menu, self.menu = self.menu, None
        self.scene_menu = None                  # 跟着托盘菜单一起销毁
        if menu is not None:
            menu.deleteLater()
        self.actions = {}

    def refresh_labels(self) -> None:
        """菜单弹出前按当前语言 / 录音状态刷一次文案。"""
        if self.icon is None:
            return
        engine = self.ctx.engine
        try:
            recording = engine is not None and engine.phase == PHASE_RECORDING
        except Exception:                       # noqa: BLE001
            recording = False
        self.icon.setToolTip(tr(APP_TITLE))
        self.actions["show"].setText(tr("显示窗口"))
        self.actions["toggle"].setText(button_label(recording))
        self.actions["type"].setText(tr("打字说话"))
        self.actions["dictation"].setText(tr("边说边粘贴到当前窗口"))
        self.actions["dictation"].setChecked(self.ctx.settings.dictation_paste)
        self.actions["speaker"].setText(tr("扬声器通道"))
        self.actions["speaker"].setChecked(bool(self.ctx.speaker and self.ctx.speaker.active()))
        self.actions["tts"].setText(tr("同声传译"))
        self.actions["tts"].setChecked(self.ctx.settings.tts_enabled)
        self.actions["pet"].setText(tr("译译"))
        self.actions["pet"].setChecked(self.ctx.settings.pet_enabled)
        self.actions["quit"].setText(tr("退出"))
        self._fill_scenes()

    def _fill_scenes(self) -> None:
        """「场景」子菜单：存了场景才有。"""
        menu, scenes = self.scene_menu, self.ctx.scenes
        if menu is None or scenes is None:
            return
        menu.setTitle(tr("场景"))
        menu.clear()
        current = self.ctx.settings.scene_current
        for item in scenes.items:
            action = menu.addAction(item["name"].replace("&", "&&"))
            action.setCheckable(True)
            action.setChecked(item["id"] == current)
            action.triggered.connect(lambda _c=False, i=item["id"]: scenes.switch(i))
        menu.menuAction().setVisible(bool(scenes.items))

    def _toggle(self) -> None:
        self._post("toggle")

    def _post(self, event: str) -> None:
        """和对应热键走同一条路，行为不会两样。"""
        self.ctx.bridge.post(event, {})

    def _toggle_pet(self) -> None:
        s = self.ctx.settings
        s.pet_enabled = not s.pet_enabled
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("pet_enabled")     # 桌宠控制器和页面开关跟着变

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            self._show_window()

    # ---------- 关闭行为 ----------
    def ask_close(self) -> None:
        """窗口右上角 × / 系统关闭：问一次要退出还是只收进托盘。"""
        host = self.ctx.host
        if self.ctx.closing:
            return
        if host is None:
            self._quit()
            return
        if self.window.isMinimized() or not self.window.isVisible():
            self._show_window()                 # 从任务栏上关的：先让浮层看得见
        if host.active:
            return                              # 已经有一个浮层了，别叠第二个

        def done(choice: object) -> None:
            if choice == "quit":
                self._quit()
            elif choice == "background":
                self.minimize_to_tray()

        host.choice(
            "关闭 LCSAY？",
            "后台运行时，识别和翻译照常工作。",
            [("退出", "quit", "primary"),
             ("后台运行", "background", ""),
             ("取消", "cancel", "ghost")],
            on_done=done, width=420,
        )

    def minimize_to_tray(self) -> None:
        """「后台运行」：收进托盘，程序继续跑。"""
        if self.icon is not None:
            self.window.hide()
            self.ctx.flash(tr("已收进托盘，右键托盘图标可以退出"))
        else:
            self.window.showMinimized()
            self.ctx.flash(tr("已最小化到任务栏（托盘不可用）"))
