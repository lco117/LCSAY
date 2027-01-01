"""热键呼出的悬浮输入条：打一句、回车，焦点还给刚才的游戏。

只有一行：输入框、「不翻译」开关和一个 ☆。
常用语的发、存、删都在 ☆ 里，和首页打字框旁边那个是同一个菜单。
"""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import phrases
from ..i18n import tr
from . import icons, phrase_menu
from .context import AppContext
from .screens import ScreenKeeper
from .widgets.type_box import RawToggle, TypeLine

WIDTH = 520
RAISE_PX = 140              # 离屏幕下沿多高
MENU_GAP = 6                # ☆ 菜单和输入条之间
SAVED_MS = 1500             # 存下一句后 ☆ 亮多久


def foreground_window() -> int:
    if sys.platform == "linux":
        from ..linux import x11

        return x11.foreground_window()
    if os.name != "nt":
        return 0
    try:
        import ctypes

        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:                           # noqa: BLE001
        return 0


def bring_to_front(handle: int) -> None:
    if sys.platform == "linux":
        from ..linux import x11

        x11.activate(handle)
        return
    if os.name != "nt" or not handle:
        return
    try:
        import ctypes

        ctypes.windll.user32.SetForegroundWindow(ctypes.c_void_p(handle))
    except Exception:                           # noqa: BLE001
        pass


class QuickInput(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint)
        self.ctx = ctx
        self._previous = 0
        self.setWindowTitle(tr("打字说话"))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame(self)
        card.setObjectName("QuickBar")
        outer.addWidget(card)
        row = QHBoxLayout(card)
        row.setContentsMargins(14, 5, 8, 5)
        row.setSpacing(6)
        mark = QLabel(card)
        mark.setPixmap(icons.icon("pencil", ctx.tokens.dim, 16).pixmap(16, 16))
        row.addWidget(mark)
        self.line = TypeLine(ctx, card, suggest_above=True)
        self.line.setObjectName("QuickEdit")
        self.line.sent.connect(lambda _t: self.dismiss())
        self.line.dismissed.connect(self.dismiss)
        row.addWidget(self.line, 1)
        self.raw_btn = RawToggle(ctx, card, wordy=True)
        row.addWidget(self.raw_btn)
        self.star = QToolButton(card)
        self.star.setAutoRaise(True)
        self.star.setFixedSize(30, 30)
        self.star.setCursor(Qt.CursorShape.PointingHandCursor)
        self.star.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        tip = tr("常用语：存几句常说的话，点一下就翻译发出去")
        self.star.setToolTip(tip)
        self.star.setAccessibleName(tip)
        self.star.clicked.connect(self.open_menu)
        row.addWidget(self.star)
        self._glow = QTimer(self)
        self._glow.setSingleShot(True)
        self._glow.setInterval(SAVED_MS)
        self._glow.timeout.connect(lambda: self._show_star(False))
        self._show_star(False)
        self.setFixedWidth(WIDTH)
        for number in range(1, phrases.LIMIT + 1):
            QShortcut(QKeySequence(f"Alt+{number}"), self,
                      lambda i=number - 1: self.say_phrase(i))
        ScreenKeeper(self)

    # ---------- 常用语 ----------
    def _show_star(self, on: bool) -> None:
        t = self.ctx.tokens
        self.star.setIcon(icons.icon("star_on" if on else "star", t.warn if on else t.dim, 16))

    def build_menu(self) -> QMenu:
        before = len(phrases.clean(self.ctx.settings.phrases))
        menu = phrase_menu.build(self.ctx, self, self.line.text(), on_sent=self.dismiss)

        def picked() -> None:
            if len(phrases.clean(self.ctx.settings.phrases)) > before:
                self._show_star(True)           # 存进去了：主窗口多半没开着，在这里亮一下
                self._glow.start()

        # 等这一项自己的动作做完再看
        menu.triggered.connect(lambda _a: QTimer.singleShot(0, self, picked))
        menu.aboutToHide.connect(lambda: QTimer.singleShot(0, self, self._menu_closed))
        return menu

    def open_menu(self) -> None:
        """往上弹：输入条在屏幕下方，菜单朝下会盖住它。"""
        menu = self.build_menu()
        size = menu.sizeHint()
        corner = self.mapToGlobal(QPoint(self.width(), 0))
        menu.popup(QPoint(corner.x() - size.width(), corner.y() - size.height() - MENU_GAP))

    def _menu_closed(self) -> None:
        if not self.isVisible() or QApplication.activePopupWidget() is not None:
            return
        if self.isActiveWindow():
            self.line.setFocus()
        else:
            self.hide()                         # 开着菜单时点了别的窗口

    def say_phrase(self, index: int) -> None:
        items = phrases.clean(self.ctx.settings.phrases)
        if not 0 <= index < len(items):
            return
        draft = self.line.text()
        self.line.setText(items[index])
        if self.line.submit():
            self.line.setText(draft)            # 打到一半的字还在

    def toggle(self) -> None:
        if self.isVisible() and self.isActiveWindow():
            self.dismiss()
        else:
            self.popup()

    def _place(self) -> None:
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        area: QRect = screen.availableGeometry()
        self.adjustSize()
        self.move(area.center().x() - self.width() // 2,
                  area.bottom() - self.height() - RAISE_PX)

    def popup(self) -> None:
        mine = int(self.winId())
        front = foreground_window()
        if front != mine:
            self._previous = front
        self._place()
        self.show()
        self.raise_()
        self.activateWindow()
        bring_to_front(mine)
        self.line.setFocus()
        self.line.selectAll()

    def dismiss(self) -> None:
        if not self.isVisible():
            return
        was_active = self.isActiveWindow()
        self.hide()
        if was_active:                          # 用户自己点到别处时，不把焦点抢回去
            bring_to_front(self._previous)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow() \
                and QApplication.activePopupWidget() is None:
            self.hide()                         # 打到一半点别处：字留着，下次还在
