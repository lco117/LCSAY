"""九宫格：选窗口摆在视野的哪个角（中间那格是视线本身，不能选，所以是 8 选 1）。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import QButtonGroup, QGridLayout, QPushButton, QWidget

from ...i18n import tr
from ..theme import current_tokens

#: 每一格：(行, 列, 存进设置的值)
CELLS = (
    (0, 0, "tl"), (0, 1, "t"), (0, 2, "tr"),
    (1, 0, "l"), (1, 2, "r"),
    (2, 0, "bl"), (2, 1, "b"), (2, 2, "br"),
)
SPOTS = tuple(cell[2] for cell in CELLS)
NAMES = {"tl": "左上", "t": "正上", "tr": "右上", "l": "左边", "r": "右边",
         "bl": "左下", "b": "正下", "br": "右下"}


class SpotGrid(QWidget):
    #: 用户点了某一格（程序里 `select` 不发）
    picked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        group = QButtonGroup(self)
        self.buttons: dict[str, QPushButton] = {}
        for row, column, key in CELLS:
            button = QPushButton("", self)
            button.setProperty("kind", "segment")
            button.setCheckable(True)
            button.setFixedSize(34, 26)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(tr(NAMES[key]))
            button.setAccessibleName(tr(NAMES[key]))
            button.clicked.connect(lambda _c=False, k=key: self.picked.emit(k))
            group.addButton(button)
            grid.addWidget(button, row, column)
            self.buttons[key] = button
        eye = QPushButton("●", self)                  # 中间是视线：只做摆设
        eye.setEnabled(False)
        eye.setFlat(True)
        eye.setFixedSize(34, 26)
        grid.addWidget(eye, 1, 1)

    def select(self, key: str) -> None:
        if key in self.buttons:
            self.buttons[key].setChecked(True)

    def showEvent(self, event: QShowEvent) -> None:        # noqa: N802
        """没选中的格子画一圈虚线，免得看上去像空的；主题换了，下次显示时跟着换颜色。"""
        super().showEvent(event)
        dim = current_tokens().dim
        for button in self.buttons.values():
            button.setStyleSheet(
                f"QPushButton:!checked {{ border: 1px dashed {dim}; border-radius: 6px; }}")
