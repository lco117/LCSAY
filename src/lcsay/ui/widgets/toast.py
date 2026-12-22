"""浮在页面下方正中的一条提示：出现几秒自己收起，鼠标停在上面就先不收。可以带一个按钮（撤销）。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPropertyAnimation, Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from ...ui_common import status_level

#: 各级别停留多久（毫秒）
STAY_MS = {"info": 3500, "warn": 6000, "error": 9000}
ACTION_MS = 7000               # 带按钮的要给人时间反应
FADE_MS = 140
MAX_WIDTH = 560
MARGIN = 24                    # 离区域左右两边至少这么远
BOTTOM = 16


class Toast(QFrame):
    """`parent` 盖住谁就浮在谁上面；水平方向对着 `anchor`（它的一个子控件）居中。"""

    def __init__(self, parent: QWidget, anchor: QWidget) -> None:
        super().__init__(parent)
        self.anchor = anchor
        self.setObjectName("Toast")
        row = self._row = QHBoxLayout(self)
        row.setContentsMargins(16, 8, 12, 8)
        row.setSpacing(14)
        self.label = QLabel(self)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.label.setWordWrap(True)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.label, 1)
        self.button = QPushButton(self)
        self.button.setProperty("kind", "link")
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.clicked.connect(self._act)
        row.addWidget(self.button)
        self._action: Callable[[], None] | None = None
        self._stay = STAY_MS["info"]
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self._fade: QPropertyAnimation | None = None
        anchor.installEventFilter(self)
        self.button.hide()
        self.hide()

    def text(self) -> str:
        return self.label.text()

    def show_text(self, text: str, action: str = "",
                  run: Callable[[], None] | None = None) -> None:
        """`text` / `action` 已经翻译过；空串 = 立刻收起。"""
        level = status_level(text) if text else "info"
        self.label.setText(text)
        self._action = run if action else None
        self.button.setText(action)
        self.button.setVisible(bool(action))
        self.setProperty("level", level)
        for widget in (self, self.label):
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        if not text:
            self._timer.stop()
            self.hide()
            return
        self._stay = max(STAY_MS.get(level, STAY_MS["info"]), ACTION_MS if action else 0)
        fresh = self.isHidden()
        self.show()
        self._place()
        self.raise_()
        self._timer.start(self._stay)
        if fresh:
            self._fade_in()

    def _act(self) -> None:
        run, self._action = self._action, None
        self.hide()
        if run is not None:
            run()

    def _fade_in(self) -> None:
        effect = QGraphicsOpacityEffect(self)
        effect.setOpacity(0.0)
        self.setGraphicsEffect(effect)
        anim = QPropertyAnimation(effect, b"opacity", self)
        anim.setDuration(FADE_MS)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda: self.setGraphicsEffect(None))  # type: ignore[arg-type]
        self._fade = anim
        anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)    # 别每提示一次攒一个

    def _place(self) -> None:
        area = self.anchor.geometry()
        limit = max(160, min(MAX_WIDTH, area.width() - MARGIN * 2))
        self.ensurePolished()
        self.label.ensurePolished()
        wanted = self.label.fontMetrics().horizontalAdvance(self.label.text()) + 36
        if not self.button.isHidden():
            wanted += self.button.sizeHint().width() + 14
        width = min(limit, max(wanted, 140))
        self.setFixedWidth(width)
        self._row.activate()
        height = max(self._row.totalHeightForWidth(width), 38)
        self.setFixedHeight(height)
        self.move(area.x() + (area.width() - width) // 2, area.bottom() - height - BOTTOM)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (watched is self.anchor and not self.isHidden()
                and event.type() in (QEvent.Type.Resize, QEvent.Type.Move)):
            self._place()
        return super().eventFilter(watched, event)

    def enterEvent(self, event) -> None:
        self._timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._timer.start(self._stay)
        super().leaveEvent(event)
