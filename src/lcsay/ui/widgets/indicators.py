"""首页的两个状态控件：状态胶囊（圆点 + 文字）与 14 根竖条的输入电平。"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..theme import current_tokens

#: 电平条每根的相对高度（设计稿那条「中间高两边低」的轮廓）
LEVEL_PROFILE = (6, 10, 16, 24, 30, 34, 26, 20, 24, 30, 22, 14, 10, 6)
LEVEL_HEIGHT = 44


def _tone_color(tone: str) -> str:
    t = current_tokens()
    return {"ok": t.ok, "warn": t.warn, "danger": t.danger,
            "accent": t.accent}.get(tone, t.dim)


class StatusPill(QWidget):
    """24 px 高的圆角胶囊：淡底 + 实心圆点 + 文字，颜色按档位（dim/ok/warn/danger/accent）。"""

    def __init__(self, text: str = "", tone: str = "dim", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = text
        self._tone = tone
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        font = self.font()
        font.setPixelSize(12)
        font.setWeight(font.Weight.Medium)
        self.setFont(font)

    def set_state(self, text: str, tone: str) -> None:
        if text == self._text and tone == self._tone:
            return
        resize = text != self._text
        self._text, self._tone = text, tone
        if resize:
            self.updateGeometry()
        self.update()

    @property
    def text(self) -> str:
        return self._text

    def sizeHint(self) -> QSize:
        width = QFontMetrics(self.font()).horizontalAdvance(self._text)
        return QSize(10 + 7 + 6 + width + 10, 24)

    def paintEvent(self, _event) -> None:
        color = QColor(_tone_color(self._tone))
        soft = QColor(color)
        soft.setAlphaF(0.14)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(soft)
        painter.drawRoundedRect(QRectF(self.rect()), 12, 12)
        painter.setBrush(color)
        painter.drawEllipse(QRectF(10, (self.height() - 7) / 2, 7, 7))
        painter.setPen(color)
        painter.setFont(self.font())
        painter.drawText(self.rect().adjusted(23, 0, 0, 0),
                         int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                         self._text)
        painter.end()


class LevelMeter(QWidget):
    """14 根 4 px 宽的竖条：电平越高亮得越多，轮廓中间高两边低。"""

    BAR_W = 4
    GAP = 3

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._level = 0.0
        self._shown = 0.0
        count = len(LEVEL_PROFILE)
        self.setFixedSize(count * self.BAR_W + (count - 1) * self.GAP, LEVEL_HEIGHT)
        self.setAccessibleName("输入电平")

    def set_level(self, level: float) -> None:
        """0~1。上升立刻跟、回落慢一点：看着不抖。"""
        level = max(0.0, min(1.0, float(level or 0.0)))
        self._level = level
        shown = level if level > self._shown else self._shown * 0.82 + level * 0.18
        if abs(shown - self._shown) > 0.004:
            self._shown = shown
            self.update()

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        peak = max(LEVEL_PROFILE)
        lit, idle = QColor(t.accent), QColor(t.track)
        for index, profile in enumerate(LEVEL_PROFILE):
            full = LEVEL_HEIGHT * profile / peak
            height = max(4.0, full * min(1.0, self._shown * 1.6))
            x = index * (self.BAR_W + self.GAP)
            painter.setBrush(lit if self._shown > 0.02 else idle)
            painter.drawRoundedRect(QRectF(x, LEVEL_HEIGHT - height, self.BAR_W, height), 2, 2)
        painter.end()
