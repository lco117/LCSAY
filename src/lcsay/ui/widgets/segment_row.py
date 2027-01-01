"""一排互斥按钮：几种选法并排摆着，选中的那个一眼看得出来。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QButtonGroup, QFrame, QHBoxLayout, QPushButton, QWidget


class SegmentRow(QFrame):
    #: 用户点了另一个（程序里 `select` 不发）
    picked = Signal(str)

    def __init__(self, options: list[tuple[str, str]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "segment")
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(3)
        self.group = QButtonGroup(self)
        self.buttons: dict[str, QPushButton] = {}
        for key, label in options:
            if self.buttons:                        # 按钮之间画一道分隔线
                line = QFrame(self)
                line.setProperty("role", "segment-line")
                line.setFixedSize(1, 16)
                row.addWidget(line, 0, Qt.AlignmentFlag.AlignVCenter)
            button = QPushButton(label, self)
            button.setProperty("kind", "segment")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _c=False, k=key: self.picked.emit(k))
            self.group.addButton(button)
            row.addWidget(button, 1)
            self.buttons[key] = button

    def select(self, key: str) -> None:
        self.buttons[key].setChecked(True)

    def show_only(self, key: str) -> None:
        """选中这个；没有对应的按钮（别处填了别的值）就一个都不选。"""
        self.group.setExclusive(False)
        for name, button in self.buttons.items():
            button.setChecked(name == key)
        self.group.setExclusive(True)
