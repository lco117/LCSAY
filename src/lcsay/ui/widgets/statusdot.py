"""状态点：侧边栏底部的一行 —— 绿 / 橙 / 红圆点加短标签，悬停看原因，可点。

圆点落在导航图标那一列，标签和导航文字对齐；侧边栏折叠后只剩圆点（位置不跳）。
有问题的行在右边多写一个「注意 / 异常」，放不下就省掉（悬停仍看得到原因）。
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

from ...i18n import tr
from ...probes import BAD, OK, WARN, Probe
from ..theme import current_tokens

DOT, HEIGHT, RADIUS = 8, 28, 8
DOT_X = 18                   # 圆点左缘：对准导航图标的中线，折叠后正好居中
TEXT_X = 44                  # 与导航文字对齐
END_PAD = 8
NARROW_W = 100               # 窄于这个宽度（折叠 / 正在收起）只画圆点


class StatusDot(QAbstractButton):
    def __init__(self, label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.level = WARN
        self.reason = ""
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(HEIGHT)
        self.set_label(label)

    def set_label(self, label: str) -> None:
        """`label` 是中文原文：换界面语言时再调一次。"""
        self.setText(tr(label))
        self._refresh_tip()

    def set_probe(self, probe: Probe) -> None:
        self.level, self.reason = probe.level, probe.reason
        self._refresh_tip()
        self.update()

    def _refresh_tip(self) -> None:
        self.setToolTip(f"{self.text()} · {self.reason}" if self.reason else self.text())
        self.setAccessibleDescription(self.reason)

    def badge(self) -> str:
        """右边那个词：正常时不写。"""
        return {OK: "", WARN: tr("注意"), BAD: tr("异常")}[self.level]

    def sizeHint(self) -> QSize:
        return QSize(TEXT_X, HEIGHT)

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
        painter.drawEllipse(QRectF(DOT_X, (self.height() - DOT) / 2, DOT, DOT))
        if self.width() >= NARROW_W:
            area = QRectF(TEXT_X, 0, self.width() - TEXT_X - END_PAD, self.height())
            metrics = QFontMetrics(self.font())
            middle = Qt.AlignmentFlag.AlignVCenter
            painter.setPen(QColor(t.text if self.underMouse() or self.level != OK else t.dim))
            painter.drawText(area, middle | Qt.AlignmentFlag.AlignLeft, self.text())
            badge = self.badge()
            used = metrics.horizontalAdvance(self.text()) + metrics.horizontalAdvance(badge)
            if badge and used + END_PAD <= area.width():
                painter.setPen(color)
                painter.drawText(area, middle | Qt.AlignmentFlag.AlignRight, badge)
        painter.end()
