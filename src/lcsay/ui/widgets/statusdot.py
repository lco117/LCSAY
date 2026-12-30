"""状态点：窗口底部状态条里的一项 —— 绿 / 橙 / 红圆点加小字标签，悬停看原因，可点。"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

from ...i18n import tr
from ...probes import BAD, OK, WARN, Probe
from ..theme import current_tokens

DOT, HEIGHT, RADIUS = 7, 22, 6
PAD, GAP = 8, 6
FONT_PX = 11


class StatusDot(QAbstractButton):
    def __init__(self, label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.level = WARN
        self.reason = ""
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(HEIGHT)
        self.set_label(label)

    def set_label(self, label: str) -> None:
        """`label` 是中文原文：换界面语言时再调一次。"""
        self.setText(tr(label))
        self._refresh_tip()
        self.updateGeometry()

    def set_probe(self, probe: Probe) -> None:
        self.level, self.reason = probe.level, probe.reason
        self._refresh_tip()
        self.update()

    def _refresh_tip(self) -> None:
        word = {OK: "", WARN: tr("注意"), BAD: tr("异常")}[self.level]
        title = f"{self.text()}（{word}）" if word else self.text()
        self.setToolTip(f"{title} · {self.reason}" if self.reason else title)
        self.setAccessibleDescription(self.reason)

    def _font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(FONT_PX)
        return font

    def sizeHint(self) -> QSize:
        width = QFontMetrics(self._font()).horizontalAdvance(self.text())
        return QSize(PAD + DOT + GAP + width + PAD, HEIGHT)

    def paintEvent(self, event) -> None:
        t = current_tokens()
        color = QColor({OK: t.ok, WARN: t.warn, BAD: t.danger}[self.level])
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        if self.underMouse():
            painter.setBrush(QColor(t.hover))
            painter.drawRoundedRect(QRectF(self.rect()), RADIUS, RADIUS)
        painter.setBrush(color)
        painter.drawEllipse(QRectF(PAD, (self.height() - DOT) / 2, DOT, DOT))
        painter.setFont(self._font())
        painter.setPen(QColor(t.text if self.underMouse() or self.level != OK else t.dim))
        left = PAD + DOT + GAP
        painter.drawText(QRectF(left, 0, self.width() - left, self.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        painter.end()
