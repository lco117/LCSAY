"""热键呼出的悬浮输入条：打一句、回车，焦点还给刚才的游戏。"""

from __future__ import annotations

import os

from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QCursor, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import phrases
from ..i18n import tr
from .context import AppContext
from .screens import ScreenKeeper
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
        self.grid = QGridLayout()
        self.grid.setSpacing(6)
        for column in range(3):
            self.grid.setColumnStretch(column, 1)
        layout.addLayout(self.grid)
        self.chips: list[QPushButton] = []
        row = QHBoxLayout()
        self.hint = QLabel(tr("回车发送 · Esc 关闭 · ↑↓ 翻之前打过的"), card)
        self.hint.setProperty("role", "hint")
        row.addWidget(self.hint)
        row.addStretch(1)
        self.keep = QPushButton(tr("☆ 存为常用语"), card)
        self.keep.setProperty("kind", "ghost")
        self.keep.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.keep.clicked.connect(self.keep_phrase)
        row.addWidget(self.keep)
        layout.addLayout(row)
        self.setFixedWidth(WIDTH)
        for number in range(1, phrases.LIMIT + 1):
            QShortcut(QKeySequence(f"Alt+{number}"), self,
                      lambda i=number - 1: self.say_phrase(i))
        ScreenKeeper(self)
        self._fill_phrases()

    # ---------- 常用语 ----------
    def _fill_phrases(self) -> None:
        for chip in self.chips:
            self.grid.removeWidget(chip)
            chip.hide()
            chip.deleteLater()
        self.chips = []
        for index, text in enumerate(phrases.clean(self.ctx.settings.phrases)):
            short = text if len(text) <= 14 else text[:13] + "…"
            chip = QPushButton(f"{index + 1}  {short}".replace("&", "&&"), self)
            chip.setToolTip(tr("Alt+{n} 发送 · 右键删除\n{phrase}", n=index + 1, phrase=text))
            chip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            chip.clicked.connect(lambda _c=False, i=index: self.say_phrase(i))
            chip.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            chip.customContextMenuRequested.connect(
                lambda pos, t=text, c=chip: self._phrase_menu(t, c.mapToGlobal(pos)))
            self.grid.addWidget(chip, index // 3, index % 3)
            self.chips.append(chip)
        if self.isVisible():
            self._place()

    def keep_phrase(self) -> bool:
        """把框里的字（没有就用刚发过的那句）存成常用语。"""
        text = self.line.text().strip() or (self.ctx.typed[-1] if self.ctx.typed else "")
        if not text:
            self.hint.setText(tr("先打一句，再点这里存下来"))
            return False
        items, added = phrases.add(self.ctx.settings.phrases, text)
        if not added:
            self.hint.setText(tr("已经存过了，或者满 {n} 条了", n=phrases.LIMIT))
            return False
        self._store(items)
        self.hint.setText(tr("已存为常用语"))
        return True

    def forget_phrase(self, text: str) -> None:
        self._store(phrases.remove(self.ctx.settings.phrases, text))

    def _store(self, items: list[str]) -> None:
        self.ctx.settings.phrases = items
        self.ctx.schedule_save()
        self._fill_phrases()

    def _phrase_menu(self, text: str, where: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction(tr("删除")).triggered.connect(lambda: self.forget_phrase(text))
        menu.exec(where)
        menu.deleteLater()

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
        self.hint.setText(tr("回车发送 · Esc 关闭 · ↑↓ 翻之前打过的"))
        self._fill_phrases()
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
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            self.hide()                         # 打到一半点别处：字留着，下次还在
