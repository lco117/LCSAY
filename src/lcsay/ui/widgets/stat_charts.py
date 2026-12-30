"""统计页的图表控件（QPainter 自己画）和「暂无数据」占位。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QLabel, QPushButton, QSizePolicy, QToolTip, QVBoxLayout, QWidget

from ...i18n import tr
from ...ui_common import _mix
from ..theme import current_tokens

NO_DATA = "还没有数据：说几句话就有了。"


def font(px: int, bold: bool = False) -> QFont:
    made = QFont()
    made.setPixelSize(px)
    made.setWeight(QFont.Weight.Medium if bold else QFont.Weight.Normal)
    return made


class Chart(QWidget):
    """所有图表的基类：数据变了只调 update()。"""

    def __init__(self, height: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(height)

    def _empty(self, painter: QPainter, text: str) -> None:
        painter.setPen(QColor(current_tokens().dim))
        painter.setFont(font(13))
        painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), tr(text))


class Bars(Chart):
    """一排竖条：`data` 是 (横轴文字, 数值)。`every` 控制隔几个标一次横轴。"""

    def __init__(self, height: int = 180, every: int = 2, values: bool = True,
                 parent: QWidget | None = None) -> None:
        super().__init__(height, parent)
        self.every, self.values = every, values
        self.data: list[tuple[str, float]] = []
        self.format: Callable[[float], str] = lambda v: str(int(v))

    def set_data(self, data: list, fmt: Callable[[float], str] | None = None) -> None:
        self.data = [(str(label), float(value or 0)) for label, value in (data or [])]
        if fmt is not None:
            self.format = fmt
        self.update()

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.data:
            self._empty(painter, NO_DATA)
            return
        pad_l, pad_r, pad_t, pad_b = 8, 8, 16, 22
        plot_w = max(10, self.width() - pad_l - pad_r)
        plot_h = max(10, self.height() - pad_t - pad_b)
        peak = max([n for _, n in self.data] + [1.0])
        slot = plot_w / len(self.data)
        bar_w = max(4.0, slot * 0.55)
        base = pad_t + plot_h
        painter.setFont(font(11))
        for i, (label, value) in enumerate(self.data):
            x = pad_l + slot * (i + 0.5)
            bar_h = plot_h * (value / peak) if value else 0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t.accent if value else t.alt))
            painter.drawRoundedRect(QRectF(x - bar_w / 2, base - max(bar_h, 3), bar_w,
                                           max(bar_h, 3)), 3, 3)
            painter.setPen(QColor(t.dim))
            if value and self.values:
                painter.drawText(QRectF(x - 30, base - bar_h - 16, 60, 14),
                                 int(Qt.AlignmentFlag.AlignCenter), self.format(value))
            # 隔一个标一次时从最后一天往回数，末尾两个日期才不会挤在一起
            first = len(self.data) - 1 if self.every == 2 else 0
            if (i - first) % self.every == 0:
                painter.drawText(QRectF(x - 30, base + 4, 60, 16),
                                 int(Qt.AlignmentFlag.AlignCenter), label)
        painter.setPen(QPen(QColor(t.border), 1))
        painter.drawLine(pad_l, int(base), pad_l + plot_w, int(base))


class RankBars(Chart):
    """排行：每行一个名字、一根横条、右边一段说明。名字太长就省略。"""

    ROW = 26
    MIN_ROWS = 4

    def __init__(self, rows: int = 8, parent: QWidget | None = None) -> None:
        super().__init__(self.MIN_ROWS * self.ROW + 6, parent)
        self.limit = rows
        self.rows: list[tuple[str, float, str]] = []

    def set_data(self, rows: list[tuple[str, float, str]]) -> None:
        self.rows = list(rows)[:self.limit]
        self.setFixedHeight(max(len(self.rows), self.MIN_ROWS) * self.ROW + 6)
        self.update()

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.rows:
            return
        named, noted = QFontMetricsF(font(12, bold=True)), QFontMetricsF(font(12))
        label_w = min(self.width() * 0.4,
                      max(named.horizontalAdvance(r[0]) for r in self.rows) + 8)
        note_w = max(noted.horizontalAdvance(r[2]) for r in self.rows) + 6
        bar_max = max(20.0, self.width() - label_w - note_w - 14)
        peak = max(r[1] for r in self.rows) or 1
        middle = int(Qt.AlignmentFlag.AlignVCenter)
        for i, (name, value, note) in enumerate(self.rows):
            y = 4 + i * self.ROW
            painter.setPen(QColor(t.text))
            painter.setFont(font(12, bold=True))
            painter.drawText(QRectF(0, y, label_w, 18), middle,
                             named.elidedText(name, Qt.TextElideMode.ElideRight, label_w - 6))
            bar_w = max(3.0, bar_max * (value / peak))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t.accent))
            painter.drawRoundedRect(QRectF(label_w + 4, y + 2, bar_w, 13), 3, 3)
            painter.setPen(QColor(t.dim))
            painter.setFont(font(12))
            painter.drawText(QRectF(label_w + bar_w + 12, y, note_w, 18), middle, note)


class Heatmap(Chart):
    """使用日历：一列一周（周一在上），格子越深那天说得越多。鼠标停上去看数字。"""

    CELL, GAP, TOP = 15, 3, 18

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(self.TOP + 7 * (self.CELL + self.GAP) + 2, parent)
        self.setMouseTracking(True)
        self.days: list[tuple[date, int, float]] = []

    def set_data(self, days: list) -> None:
        self.days = [(date.fromisoformat(d), int(n), float(s)) for d, n, s in (days or [])]
        self.setMinimumWidth(self._columns() * (self.CELL + self.GAP))
        self.update()

    def _columns(self) -> int:
        if not self.days:
            return 14
        return (len(self.days) + self.days[0][0].weekday() + 6) // 7

    def _cells(self) -> list[tuple[QRectF, date, int, float]]:
        if not self.days:
            return []
        offset, step = self.days[0][0].weekday(), self.CELL + self.GAP
        left = max(0.0, (self.width() - self._columns() * step) / 2)
        return [(QRectF(left + (i + offset) // 7 * step, self.TOP + (i + offset) % 7 * step,
                        self.CELL, self.CELL), day, count, seconds)
                for i, (day, count, seconds) in enumerate(self.days)]

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cells = self._cells()
        if not cells:
            self._empty(painter, NO_DATA)
            return
        peak = max(count for _r, _d, count, _s in cells) or 1
        painter.setFont(font(11))
        month = 0
        labelled = -100.0
        for rect, day, count, _seconds in cells:
            if day.month != month and rect.x() - labelled > 40:
                month, labelled = day.month, rect.x()
                painter.setPen(QColor(t.dim))
                painter.drawText(QRectF(rect.x(), 0, 40, 14),
                                 int(Qt.AlignmentFlag.AlignVCenter), day.strftime("%m-%d"))
            # 分四档：一天说得特别多时，其余日子也看得出来
            level = 0 if not count else min(4, 1 + int(count / peak * 3.999))
            color = t.track if not level else _mix(t.accent, t.surface, (4 - level) * 0.2)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(rect, 3, 3)

    def day_tip(self, x: float, y: float) -> str:
        for rect, day, count, seconds in self._cells():
            if rect.contains(x, y):
                return tr("{date}：{n} 句，说话 {m} 分钟", date=day.isoformat(), n=count,
                          m=round(seconds / 60))
        return ""

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        at = event.position()
        tip = self.day_tip(at.x(), at.y())
        if tip:
            QToolTip.showText(event.globalPosition().toPoint(), tip, self)
        else:
            QToolTip.hideText()


class Slot(QWidget):
    """图表加一个占位：没数据时换成一句说明和「去开启」按钮。"""

    def __init__(self, chart: QWidget, navigate: Callable[[str], None],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.chart, self.target = chart, ""
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(chart)
        self.note = QLabel(self)
        self.note.setProperty("role", "hint")
        self.note.setWordWrap(True)
        self.note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.button = QPushButton(self)
        self.button.clicked.connect(lambda: navigate(self.target))
        column.addStretch(1)
        column.addWidget(self.note)
        column.addWidget(self.button, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addStretch(1)
        self.setMinimumHeight(min(chart.minimumHeight(), 150))
        self.show_chart()

    def show_chart(self) -> None:
        self.chart.show()
        self.note.hide()
        self.button.hide()

    def show_empty(self, text: str, button: str = "", target: str = "") -> None:
        self.chart.hide()
        self.note.setText(text)
        self.note.show()
        self.target = target
        self.button.setText(button)
        self.button.setVisible(bool(button))
