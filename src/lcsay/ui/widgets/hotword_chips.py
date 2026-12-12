"""热词胶囊：一行排多个、放不下自动换行，每个带一个 ✕。"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from ...i18n import tr
from ...settings import HOTWORD_MAX_CHARS


class FlowLayout(QLayout):
    """从左往右排，这一行放不下就换到下一行。"""

    def __init__(self, parent: QWidget | None = None, spacing: int = 6) -> None:
        super().__init__(parent)
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)
        self._items: list[QLayoutItem] = []

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), move=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, move=True)

    def _arrange(self, rect: QRect, move: bool) -> int:
        x, y, line = rect.x(), rect.y(), 0
        for item in self._items:
            size = item.sizeHint()
            if x > rect.x() and x + size.width() > rect.right() + 1:
                x, y, line = rect.x(), y + line + self.spacing(), 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), size))
            x += size.width() + self.spacing()
            line = max(line, size.height())
        return y + line - rect.y()


class ChipBox(QWidget):
    """一组热词胶囊。点 ✕ 发 `removed(词)`。"""

    removed = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.flow = FlowLayout(self)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._terms: list[str] = []

    def terms(self) -> list[str]:
        return list(self._terms)

    def set_terms(self, terms: list[str]) -> None:
        self._terms = list(terms)
        while (item := self.flow.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        for term in self._terms:
            chip = self._chip(term)
            self.flow.addWidget(chip)
            chip.show()
        self._fit()

    def _chip(self, term: str) -> QFrame:
        chip = QFrame(self)
        chip.setProperty("role", "word")
        chip.setMinimumHeight(26)                # 矮过圆角的两倍 Qt 就画成直角
        row = QHBoxLayout(chip)
        row.setContentsMargins(11, 3, 5, 3)
        row.setSpacing(4)
        too_long = len(term) > HOTWORD_MAX_CHARS
        # 以前粘进来的整句照样显示（能删掉），但截短，别把页面撑宽
        label = QLabel(term[:HOTWORD_MAX_CHARS] + "…" if too_long else term, chip)
        label.setTextFormat(Qt.TextFormat.PlainText)
        if too_long:
            label.setProperty("role", "danger")
            chip.setToolTip(tr("超过 40 个字，识别时会忽略"))
        row.addWidget(label)
        drop = QPushButton("✕", chip)
        drop.setProperty("kind", "drop")
        drop.setCursor(Qt.CursorShape.PointingHandCursor)
        drop.setToolTip(tr("删除"))
        drop.clicked.connect(lambda _c=False, t=term: self.removed.emit(t))
        row.addWidget(drop)
        return chip

    def _fit(self) -> None:
        """换行后的高度跟宽度走；外层布局不一定问，这里直接定住。"""
        height = self.flow.heightForWidth(self.width()) if self._terms else 0
        if height != self.minimumHeight() or height != self.maximumHeight():
            self.setFixedHeight(height)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()
