"""状态控件：状态胶囊（圆点 + 文字）与 14 根竖条的麦克风频谱（首页、语音识别页、悬浮条同一套）。"""

from __future__ import annotations

import math
from collections.abc import Sequence

from PySide6.QtCore import QRectF, QSize, Qt, Signal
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


GATE_MIN_DB, GATE_MAX_DB = -100, 0      # 阈值条的量程，条长与圆点用同一把尺


class ThresholdBar(QWidget):
    """放大的横向电平条 + 可拖的音量阈值圆点。

    条的长度是实时输入电平（`level_ratio`，-70 ~ -20 dB）；圆点是阈值。
    圆点在最左端表示「不过滤」，此时不画圆点；拖开后，圆点左边整段罩上暗色遮罩，电平落在遮罩里显示成灰色，
    一眼看出「现在这个音量会不会被收」。
    """

    threshold_changed = Signal(int)
    HANDLE_R = 8

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.shown = 0.0
        self.threshold_db = GATE_MIN_DB
        self.setFixedHeight(28)
        self.setMinimumWidth(180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(tr("音量阈值"))

    @property
    def gate_on(self) -> bool:
        return self.threshold_db > GATE_MIN_DB

    @staticmethod
    def ratio_of(db: float) -> float:
        return (db - GATE_MIN_DB) / float(GATE_MAX_DB - GATE_MIN_DB)

    def set_level(self, level: float | None) -> None:
        """传 0~1（本条量程内的比例）；None 表示没在听，慢慢落回去。"""
        shown = smooth_level(self.shown, max(0.0, min(1.0, float(level or 0.0))))
        if abs(shown - self.shown) > 0.004:
            self.shown = shown
            self.update()

    def set_rms(self, rms: float | None) -> None:
        """直接喂 RMS（0~1 满量程），按本条的 dB 量程换算。"""
        if not rms or rms <= 0:
            self.set_level(None if rms is None else 0.0)
            return
        self.set_level(self.ratio_of(20.0 * math.log10(rms)))

    def clear_level(self) -> None:
        """立刻清空电平（停止试听后不留残影）。"""
        if self.shown:
            self.shown = 0.0
            self.update()

    def set_threshold(self, db: int) -> None:
        db = max(GATE_MIN_DB, min(GATE_MAX_DB, int(db)))
        if db != self.threshold_db:
            self.threshold_db = db
            self.update()

    def _track(self) -> tuple[float, float]:
        """圆点能走的横向范围（两端留出圆点半径，圆点不会被裁掉）。"""
        return float(self.HANDLE_R), float(self.width() - self.HANDLE_R)

    def _db_at(self, x: float) -> int:
        left, right = self._track()
        ratio = max(0.0, min(1.0, (x - left) / max(1.0, right - left)))
        return round(GATE_MIN_DB + ratio * (GATE_MAX_DB - GATE_MIN_DB))

    def _drag(self, event) -> None:
        db = self._db_at(event.position().x())
        if db != self.threshold_db:
            self.threshold_db = db
            self.update()
            self.threshold_changed.emit(db)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag(event)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._drag(event)

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        left, right = self._track()
        bar = QRectF(left, self.height() / 2 - 6, right - left, 12)
        radius = bar.height() / 2
        painter.setBrush(QColor(t.track))
        painter.drawRoundedRect(bar, radius, radius)
        mark = left + (right - left) * self.ratio_of(self.threshold_db)
        if self.gate_on:
            # 遮罩：圆点左边整段罩暗，表示这一段音量会被丢掉
            painter.save()
            painter.setClipRect(QRectF(0, 0, mark, self.height()))
            masked = QColor(t.dim)
            masked.setAlpha(110)
            painter.setBrush(masked)
            painter.drawRoundedRect(bar, radius, radius)
            painter.restore()
        if self.shown > 0.01:
            width = max(bar.height(), bar.width() * self.shown)
            fill = QRectF(bar.left(), bar.top(), width, bar.height())
            if self.gate_on:
                painter.save()                           # 遮罩里的电平：灰，不会被收
                painter.setClipRect(QRectF(0, 0, mark, self.height()))
                painter.setBrush(QColor(t.dim))
                painter.drawRoundedRect(fill, radius, radius)
                painter.restore()
            painter.save()
            painter.setClipRect(QRectF(mark if self.gate_on else 0, 0,
                                       self.width(), self.height()))
            painter.setBrush(QColor(t.accent))
            painter.drawRoundedRect(fill, radius, radius)
            painter.restore()
        if self.gate_on:
            r = self.HANDLE_R
            cy = self.height() / 2
            painter.setBrush(QColor(t.accent))
            painter.drawEllipse(QRectF(mark - r, cy - r, 2 * r, 2 * r))
            painter.setBrush(QColor("#ffffff"))
            painter.drawEllipse(QRectF(mark - r / 2, cy - r / 2, r, r))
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
