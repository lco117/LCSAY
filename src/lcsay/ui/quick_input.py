"""热键呼出的悬浮输入条：打一句、回车，焦点还给刚才的游戏。"""

from __future__ import annotations

import os

from PySide6.QtCore import QEvent, QRect, Qt
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..i18n import tr
from .context import AppContext
from .widgets.type_box import TypeLine

WIDTH = 620
RAISE_PX = 140              # 离屏幕下沿多高


def foreground_window() -> int:
    if os.name != "nt":
        return 0
    try:
        import ctypes

        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:                           # noqa: BLE001
        return 0


def bring_to_front(handle: int) -> None:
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
        card.setProperty("role", "card")
        outer.addWidget(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 10)
        self.line = TypeLine(ctx, card)
        self.line.setMinimumHeight(36)
        self.line.sent.connect(lambda _t: self.dismiss())
        self.line.dismissed.connect(self.dismiss)
        layout.addWidget(self.line)
        row = QHBoxLayout()
        self.hint = QLabel(tr("回车发送 · Esc 关闭 · ↑↓ 翻之前打过的"), card)
        self.hint.setProperty("role", "hint")
        row.addWidget(self.hint)
        row.addStretch(1)
        layout.addLayout(row)
        self.setFixedWidth(WIDTH)

    def toggle(self) -> None:
        if self.isVisible() and self.isActiveWindow():
            self.dismiss()
        else:
            self.popup()

    def popup(self) -> None:
        mine = int(self.winId())
        front = foreground_window()
        if front != mine:
            self._previous = front
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        area: QRect = screen.availableGeometry()
        self.adjustSize()
        self.move(area.center().x() - self.width() // 2,
                  area.bottom() - self.height() - RAISE_PX)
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
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            self.hide()                         # 打到一半点别处：字留着，下次还在
