"""外观设置的两个小控件：强调色色板、「− 100% +」缩放。"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from ...i18n import tr
from ...palette import ACCENTS
from ...settings import UI_SCALE_MAX, UI_SCALE_MIN, UI_SCALE_STEP
from ..theme import current_tokens

DOT = 24


class Swatch(QAbstractButton):
    def __init__(self, value: str, color: str, name: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.value, self.color = value, color
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tr(name))
        self.setAccessibleName(tr(name))
        self.setFixedSize(DOT + 8, DOT + 8)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        centre = QPointF(self.width() / 2, self.height() / 2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.color))
        painter.drawEllipse(centre, DOT / 2, DOT / 2)
        if self.isChecked() or self.hasFocus():       # 选中：外圈描一环
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(current_tokens().text), 2))
            painter.drawEllipse(centre, DOT / 2 + 3, DOT / 2 + 3)


class AccentSwatches(QWidget):
    picked = Signal(str)

    def __init__(self, current: str, parent: QWidget) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.group = QButtonGroup(self)
        self.buttons: dict[str, Swatch] = {}
        for value, name in ACCENTS:
            button = Swatch(value, value or "#4da3ff", name, self)
            button.setChecked(value == current)
            button.clicked.connect(lambda _on=False, v=value: self.picked.emit(v))
            self.group.addButton(button)
            self.buttons[value] = button
            row.addWidget(button)
        row.addStretch(1)


class ZoomControl(QWidget):
    """`applied`：本次启动实际用的比例；调得和它不一样时露出重启按钮。"""

    changed = Signal(float)
    restart = Signal()

    def __init__(self, value: float, applied: float, parent: QWidget) -> None:
        super().__init__(parent)
        self.value, self.applied = value, applied
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.minus = QPushButton("−", self)
        self.plus = QPushButton("+", self)
        self.label = QLabel(self)
        self.label.setMinimumWidth(52)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        for button, step, name in ((self.minus, -UI_SCALE_STEP, "缩小界面"),
                                   (self.plus, UI_SCALE_STEP, "放大界面")):
            button.setFixedSize(QSize(34, 30))
            button.setStyleSheet("padding: 0")
            button.setAccessibleName(tr(name))
            button.clicked.connect(lambda _on=False, d=step: self._step(d))
        self.apply = QPushButton(tr("重启并应用"), self)
        self.apply.setProperty("kind", "primary")
        self.apply.clicked.connect(self.restart)
        for widget in (self.minus, self.label, self.plus, self.apply):
            row.addWidget(widget)
        row.addStretch(1)
        self._show()

    def _step(self, delta: float) -> None:
        # 首次启动可能选了 125%：先走到相邻的整十，不然永远按不回 100%
        steps = self.value / UI_SCALE_STEP
        whole = math.floor(steps + 1e-6) + 1 if delta > 0 else math.ceil(steps - 1e-6) - 1
        value = round(min(UI_SCALE_MAX, max(UI_SCALE_MIN, whole * UI_SCALE_STEP)), 2)
        if value != self.value:
            self.value = value
            self._show()
            self.changed.emit(value)

    def _show(self) -> None:
        self.label.setText(f"{round(self.value * 100)}%")
        self.minus.setEnabled(self.value > UI_SCALE_MIN)
        self.plus.setEnabled(self.value < UI_SCALE_MAX)
        self.apply.setVisible(self.value != self.applied)
