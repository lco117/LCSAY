"""状态控件：状态胶囊（圆点 + 文字）与 14 根竖条的麦克风频谱（首页、语音识别页、悬浮条同一套）。"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget

from ...audio import SPECTRUM_BANDS
from ...i18n import tr
from ..theme import Tokens, current_tokens

METER_HEIGHT = 44
SILENT = (0.0,) * SPECTRUM_BANDS


def _tone_color(tone: str) -> str:
    t = current_tokens()
    return {"ok": t.ok, "warn": t.warn, "danger": t.danger,
            "accent": t.accent}.get(tone, t.dim)


def smooth_level(shown: float, level: float) -> float:
    """上升立刻跟、回落慢一点：看着不抖。"""
    return level if level > shown else shown * 0.72 + level * 0.28


def smooth_bands(shown: Sequence[float],
                 target: Sequence[float] | None) -> tuple[float, ...]:
    """让画着的一组柱子往新的频谱靠一步。`target` 缺了或短了的按静音补。"""
    values = [max(0.0, min(1.0, float(v))) for v in list(target or ())[:SPECTRUM_BANDS]]
    values += [0.0] * (SPECTRUM_BANDS - len(values))
    return tuple(smooth_level(s, v) for s, v in zip(shown, values, strict=True))


def bands_moved(before: Sequence[float], after: Sequence[float]) -> bool:
    """有没有哪根柱子动到值得重画。"""
    return any(abs(a - b) > 0.004 for a, b in zip(before, after, strict=True))


def paint_level_bars(painter: QPainter, area: QRectF, bands: Sequence[float], tokens: Tokens,
                     bar_w: float, gap: float) -> None:
    """在 `area` 里画那排频谱竖条（低频在左，底边对齐 `area` 底边）；静音时是一排灰点。"""
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(tokens.accent if max(bands) > 0.02 else tokens.track))
    for index, value in enumerate(bands):
        height = max(bar_w, area.height() * value)
        x = area.x() + index * (bar_w + gap)
        painter.drawRoundedRect(QRectF(x, area.bottom() - height, bar_w, height),
                                bar_w / 2, bar_w / 2)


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


class LevelBar(QWidget):
    """一条横着的音量反馈：0~1。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.shown = 0.0
        self.setFixedSize(72, 8)
        self.setAccessibleName(tr("输入电平"))

    def set_level(self, level: float | None) -> None:
        """传 None 表示没在听，慢慢落回去。"""
        shown = smooth_level(self.shown, max(0.0, min(1.0, float(level or 0.0))))
        if abs(shown - self.shown) > 0.004:
            self.shown = shown
            self.update()

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        area = QRectF(self.rect())
        radius = area.height() / 2
        painter.setBrush(QColor(t.track))
        painter.drawRoundedRect(area, radius, radius)
        if self.shown > 0.01:
            area.setWidth(max(area.height(), area.width() * self.shown))
            painter.setBrush(QColor(t.accent))
            painter.drawRoundedRect(area, radius, radius)
        painter.end()


class LevelMeter(QWidget):
    """14 根 4 px 宽的竖条：麦克风声音的实时频谱，左低右高频。"""

    BAR_W = 4
    GAP = 3

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._shown = SILENT
        self.setFixedSize(SPECTRUM_BANDS * self.BAR_W + (SPECTRUM_BANDS - 1) * self.GAP,
                          METER_HEIGHT)
        self.setAccessibleName(tr("输入电平"))

    def set_bands(self, bands: Sequence[float] | None) -> None:
        """每根 0~1；传 None 表示没在录音，柱子落回去。"""
        shown = smooth_bands(self._shown, bands)
        if bands_moved(self._shown, shown):
            self._shown = shown
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_level_bars(painter, QRectF(self.rect()), self._shown, current_tokens(),
                         self.BAR_W, self.GAP)
        painter.end()
