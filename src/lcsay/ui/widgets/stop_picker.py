"""「安静多久就停」：几档点选，最后一档「自定义」点开自己定秒数。

设置页里可以直接打数字；悬浮条的齿轮里不能打字（那个窗口不接焦点），用 − ＋ 调。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ...i18n import tr
from ..context import AppContext
from .controls import SpinBox
from .segment_row import SegmentRow

KEY = "dictation_autostop_s"
CHOICES = (15, 30, 60, 120)
CUSTOM = "custom"
LOW, HIGH = 1, 1000


def next_step(seconds: int, up: bool) -> int:
    """按一下 − ＋ 到几秒：十秒以内一秒一档，往上越调越快。"""
    step = next((size for below, size in ((10, 1), (60, 5), (300, 30))
                 if seconds < below or (seconds == below and not up)), 100)
    return (seconds // step + 1) * step if up else ((seconds - 1) // step) * step


class StopPicker(QWidget):
    #: 自定义那一格出来或收起了：外面要重新量高度
    resized = Signal()

    def __init__(self, ctx: AppContext, parent: QWidget | None = None, typing: bool = True) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._custom = False                    # 点了「自定义」，数字正好等于某一档也算
        self._last = 0
        self.segments = SegmentRow([*((str(n), tr("{n} 秒", n=n)) for n in CHOICES),
                                    (CUSTOM, tr("自定义"))], self)
        self.segments.picked.connect(self._pick)
        self.own = QWidget(self)
        row = QHBoxLayout(self.own)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.box: SpinBox | None = None
        self.amount: QLabel | None = None
        layout: QHBoxLayout | QVBoxLayout
        if typing:
            layout = QHBoxLayout(self)
            layout.setSpacing(10)
            self.box = SpinBox(self.own)
            self.box.setRange(LOW, HIGH)
            self.box.setSuffix(" " + tr("秒"))
            self.box.setFixedWidth(96)
            self.box.setKeyboardTracking(False)
            self.box.valueChanged.connect(self._write)
            row.addWidget(self.box)
        else:
            layout = QVBoxLayout(self)
            layout.setSpacing(8)
            self.less, self.more = QPushButton("−", self.own), QPushButton("+", self.own)
            for button, up in ((self.less, False), (self.more, True)):
                button.setFixedSize(34, 32)
                button.setAutoRepeat(True)
                button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(lambda _c=False, up=up: self._step(up))
            self.amount = QLabel(self.own)
            self.amount.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.amount.setMinimumWidth(64)
            for widget in (self.less, self.amount, self.more):
                row.addWidget(widget)
            row.addStretch(1)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.segments)
        layout.addWidget(self.own)
        self.reload()

    def _pick(self, key: str) -> None:
        self._custom = key == CUSTOM
        if self._custom:
            self._show()
            if self.box is not None:
                self.box.setFocus()
                self.box.selectAll()
        else:
            self._write(int(key))

    def _step(self, up: bool) -> None:
        self._write(next_step(int(self.ctx.settings.dictation_autostop_s), up))

    def _write(self, seconds: int) -> None:
        self._last = seconds = min(HIGH, max(LOW, int(seconds)))
        self.ctx.settings.dictation_autostop_s = seconds
        self.ctx.schedule_save()
        self._show()
        self.ctx.settings_changed.emit(KEY)     # 设置页和齿轮里的另一个跟着变

    def reload(self) -> None:
        """设置可能在别处改了：不是这里定的数，就按它落在哪一档来显示。"""
        seconds = int(self.ctx.settings.dictation_autostop_s)
        if seconds != self._last:
            self._custom, self._last = False, seconds
        self._show()

    def _show(self) -> None:
        seconds = int(self.ctx.settings.dictation_autostop_s)
        own = self._custom or seconds not in CHOICES
        self.segments.select(CUSTOM if own else str(seconds))
        if self.box is not None:
            self.box.blockSignals(True)
            self.box.setValue(seconds)
            self.box.blockSignals(False)
        if self.amount is not None:
            self.amount.setText(tr("{n} 秒", n=seconds))
            self.less.setEnabled(seconds > LOW)
            self.more.setEnabled(seconds < HIGH)
        if own == self.own.isHidden():
            self.own.setVisible(own)
            self.resized.emit()
