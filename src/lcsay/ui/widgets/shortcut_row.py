"""快捷键清单里的一行：编号、功能、怎么按在哪里，右边是开关和删除。

编号就是优先级，按住一行上下拖可以改顺序。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QEnterEvent, QFont, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QApplication, QSizePolicy, QToolButton, QWidget

from ...i18n import tr
from ..history.common import icon_button
from ..theme import current_tokens

ROW_H = 32
BUTTON = 26


class ShortcutRow(QWidget):
    clicked = Signal(str)
    #: (id, 指针的全局纵坐标)：拖着呢 / 松手了
    dragging = Signal(str, float)
    dropped = Signal(str, float)

    def __init__(self, key: str, number: int, action: str, detail: str, enabled: bool,
                 selected: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key, self.number = key, number
        self.action, self.detail = action, detail
        self.on, self.selected = enabled, selected
        self._press: QPointF | None = None
        self._moving = False
        self._hover = False
        self.setFixedHeight(ROW_H)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("ownDrag", True)       # VR 里按住拖是改顺序
        self.setToolTip(f"{number}  {action} — {detail}")
        self.setAccessibleName(f"{number} {action} {detail}")
        self.eye: QToolButton = icon_button(
            "eye" if enabled else "eye_off",
            tr("启用中，点一下停用") if enabled else tr("已停用，点一下启用"), self)
        self.drop_button: QToolButton = icon_button("trash", tr("删除"), self)
        for button in (self.eye, self.drop_button):
            button.setFixedSize(BUTTON, BUTTON)
        self.drop_button.setVisible(selected)   # 删除只在选中或指着时露出来

    def resizeEvent(self, event) -> None:
        top = (ROW_H - BUTTON) // 2
        self.drop_button.move(self.width() - BUTTON - 4, top)
        self.eye.move(self.width() - 2 * BUTTON - 6, top)
        super().resizeEvent(event)

    def enterEvent(self, event: QEnterEvent) -> None:
        self._hover = True
        self.drop_button.show()
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.drop_button.setVisible(self.selected)
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press, self._moving = event.globalPosition(), False
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._press is None:
            return
        moved = abs(event.globalPosition().y() - self._press.y())
        if self._moving or moved >= QApplication.startDragDistance():
            self._moving = True
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.dragging.emit(self.key, event.globalPosition().y())

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        press, self._press = self._press, None
        if press is None:
            return
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if self._moving:
            self._moving = False
            self.dropped.emit(self.key, event.globalPosition().y())
        elif self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.key)

    def paintEvent(self, _event) -> None:
        tokens = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self.selected:
            painter.setPen(QPen(QColor(tokens.accent), 1))
            fill = QColor(tokens.accent)
            fill.setAlpha(36)
            painter.setBrush(fill)
            painter.drawRoundedRect(body, 7, 7)
        elif self._hover:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(tokens.alt))
            painter.drawRoundedRect(body, 7, 7)

        badge = QRectF(6, (ROW_H - 18) / 2, 18, 18)
        painter.setPen(Qt.PenStyle.NoPen if self.selected else QPen(QColor(tokens.border), 1))
        painter.setBrush(QColor(tokens.accent) if self.selected else Qt.BrushStyle.NoBrush)
        painter.drawEllipse(badge)
        font = QFont(self.font())
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor(tokens.accent_fg if self.selected
                              else tokens.text if self.on else tokens.dim))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(self.number))

        font.setPixelSize(12)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        left, right = 32.0, self.width() - 2 * BUTTON - 12.0
        align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        action = metrics.elidedText(self.action, Qt.TextElideMode.ElideRight, int(right - left))
        painter.setPen(QColor(tokens.text if self.on else tokens.dim))
        painter.drawText(QRectF(left, 0, right - left, ROW_H), align, action)
        left += metrics.horizontalAdvance(action) + 12
        if right - left > 30:
            painter.setPen(QColor(tokens.dim))
            painter.drawText(QRectF(left, 0, right - left, ROW_H), align, metrics.elidedText(
                self.detail, Qt.TextElideMode.ElideRight, int(right - left)))
        painter.end()
