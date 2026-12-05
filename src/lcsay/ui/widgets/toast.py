"""浮在页面下方正中的一条提示：出现几秒自己收起，鼠标停在上面就先不收。"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPropertyAnimation, Qt, QTimer
from PySide6.QtWidgets import QGraphicsOpacityEffect, QLabel, QWidget

from ...ui_common import status_level

#: 各级别停留多久（毫秒）
STAY_MS = {"info": 3500, "warn": 6000, "error": 9000}
FADE_MS = 140
MAX_WIDTH = 560
MARGIN = 24                    # 离区域左右两边至少这么远
BOTTOM = 16


class Toast(QLabel):
    """`parent` 盖住谁就浮在谁上面；水平方向对着 `anchor`（它的一个子控件）居中。"""

    def __init__(self, parent: QWidget, anchor: QWidget) -> None:
        super().__init__(parent)
        self.anchor = anchor
        self.setObjectName("Toast")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self._fade: QPropertyAnimation | None = None
        anchor.installEventFilter(self)
        self.hide()

    def show_text(self, text: str) -> None:
        """`text` 已经翻译过；空串 = 立刻收起。"""
        level = status_level(text) if text else "info"
        self.setText(text)
        self.setProperty("level", level)
        self.style().unpolish(self)
        self.style().polish(self)
        if not text:
            self._timer.stop()
            self.hide()
            return
        fresh = self.isHidden()
        self._place()
        self.show()
        self.raise_()
        self._timer.start(STAY_MS.get(level, STAY_MS["info"]))
        if fresh:
            self._fade_in()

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
        anim.start()

    def _place(self) -> None:
        area = self.anchor.geometry()
        limit = max(120, min(MAX_WIDTH, area.width() - MARGIN * 2))
        self.ensurePolished()
        edges = self.contentsMargins()
        inner = self.fontMetrics().horizontalAdvance(self.text())
        # 样式表里的内边距和边框算在 sizeHint 里，这里留出余量
        width = min(limit, max(inner + edges.left() + edges.right() + 36, 120))
        self.setFixedWidth(width)
        height = max(self.heightForWidth(width), self.fontMetrics().height() + 20)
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
        self._timer.start(STAY_MS.get(str(self.property("level")), STAY_MS["info"]))
        super().leaveEvent(event)
