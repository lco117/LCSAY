"""状态点：一个绿 / 橙 / 红圆点加一个短标签，悬停看原因，可点。"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

from ...i18n import tr
from ...probes import BAD, OK, WARN, Probe
from ..theme import current_tokens

DOT, GAP, PAD, HEIGHT = 8, 5, 4, 22


class StatusDot(QAbstractButton):
    def __init__(self, label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.level = WARN
        self.setText(tr(label))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_probe(self, probe: Probe) -> None:
        self.level = probe.level
        self.setToolTip(f"{self.text()} · {probe.reason}")
        self.setAccessibleDescription(probe.reason)
        self.update()

    def sizeHint(self) -> QSize:
        width = QFontMetrics(self.font()).horizontalAdvance(self.text())
        return QSize(PAD * 2 + DOT + GAP + width, HEIGHT)

    def paintEvent(self, event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor({OK: t.ok, WARN: t.warn, BAD: t.danger}[self.level]))
        painter.drawEllipse(QRectF(PAD, (self.height() - DOT) / 2, DOT, DOT))
        painter.setPen(QColor(t.text if self.underMouse() else t.dim))
        painter.drawText(self.rect().adjusted(PAD + DOT + GAP, 0, 0, 0),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        painter.end()
