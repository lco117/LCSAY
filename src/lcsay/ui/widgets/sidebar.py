"""左侧边栏：九个页签 + 选中指示条（滑动动画）+ 折叠成只剩图标。"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QPushButton, QSizePolicy, QVBoxLayout, QWidget

from .. import icons
from ..theme import Tokens

EXPANDED_WIDTH = 200
COLLAPSED_WIDTH = 64
ITEM_HEIGHT = 40
ITEM_GAP = 2
INDICATOR_HEIGHT = 22
ANIM_MS = 180


class _Indicator(QWidget):
    """3 px 宽的强调色竖条，`pos_y` 属性带动画。"""

    def __init__(self, parent: QWidget, color: str) -> None:
        super().__init__(parent)
        self._color = QColor(color)
        self._y = 0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFixedSize(3, INDICATOR_HEIGHT)

    def set_color(self, color: str) -> None:
        self._color = QColor(color)
        self.update()

    def _get_y(self) -> int:
        return self._y

    def _set_y(self, value: int) -> None:
        self._y = int(value)
        self.move(0, self._y)

    pos_y = Property(int, _get_y, _set_y)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawRoundedRect(self.rect(), 1.5, 1.5)


class Sidebar(QWidget):
    """`current_changed(index)`：点了某一项。`collapsed_changed(bool)`：折叠状态变了。"""

    current_changed = Signal(int)
    collapsed_changed = Signal(bool)

    def __init__(self, items: Sequence[tuple[str, str]], tokens: Tokens,
                 collapsed: bool = False, parent: QWidget | None = None) -> None:
        """`items`：[(图标名, 已翻译的文案), ...]。"""
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._tokens = tokens
        self._items = list(items)
        self._index = 0
        self._collapsed = collapsed
        self.setFixedWidth(COLLAPSED_WIDTH if collapsed else EXPANDED_WIDTH)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 12)
        outer.setSpacing(0)

        self._list = QWidget(self)
        list_layout = QVBoxLayout(self._list)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.setSpacing(ITEM_GAP)
        self.buttons: list[QPushButton] = []
        for index, (_icon, label) in enumerate(self._items):
            button = QPushButton(self._list)
            button.setObjectName("NavItem")
            button.setFixedHeight(ITEM_HEIGHT)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(label if collapsed else "")
            button.setAccessibleName(label)
            button.clicked.connect(lambda _c=False, i=index: self._on_click(i))
            list_layout.addWidget(button)
            self.buttons.append(button)
        list_layout.addStretch(1)
        outer.addWidget(self._list, 1)

        self._indicator = _Indicator(self._list, tokens.accent)
        self._indicator.raise_()
        self._anim = QPropertyAnimation(self._indicator, b"pos_y", self)
        self._anim.setDuration(ANIM_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.toggle_button = QPushButton(self)
        self.toggle_button.setObjectName("NavItem")
        self.toggle_button.setFixedHeight(ITEM_HEIGHT)
        self.toggle_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_button.clicked.connect(self.toggle_collapsed)
        outer.addWidget(self.toggle_button)

        self._width_anim = QPropertyAnimation(self, b"minimumWidth", self)
        self._width_anim.setDuration(ANIM_MS)
        self._width_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._width_anim2 = QPropertyAnimation(self, b"maximumWidth", self)
        self._width_anim2.setDuration(ANIM_MS)
        self._width_anim2.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._width_anim2.finished.connect(self._refresh_texts)

        self._refresh_texts()
        self._refresh_icons()
        self._place_indicator(animate=False)

    # ---------- 状态 ----------
    @property
    def index(self) -> int:
        return self._index

    @property
    def collapsed(self) -> bool:
        return self._collapsed

    def set_current(self, index: int, animate: bool = True) -> None:
        if not 0 <= index < len(self.buttons):
            return
        self._index = index
        for i, button in enumerate(self.buttons):
            button.setProperty("active", "true" if i == index else "false")
            style = button.style()
            style.unpolish(button)
            style.polish(button)
        self._refresh_icons()
        self._place_indicator(animate)

    def _on_click(self, index: int) -> None:
        if index != self._index:
            self.set_current(index)
            self.current_changed.emit(index)

    def toggle_collapsed(self) -> None:
        self.set_collapsed(not self._collapsed)

    def set_collapsed(self, collapsed: bool, animate: bool = True) -> None:
        if collapsed == self._collapsed:
            return
        self._collapsed = collapsed
        target = COLLAPSED_WIDTH if collapsed else EXPANDED_WIDTH
        if collapsed:
            self._refresh_texts()           # 先收文字再变窄，避免文字被挤成两行
        if animate:
            for anim in (self._width_anim, self._width_anim2):
                anim.stop()
                anim.setStartValue(self.width())
                anim.setEndValue(target)
                anim.start()
        else:
            self.setFixedWidth(target)
            self._refresh_texts()
        for button, (_icon, label) in zip(self.buttons, self._items, strict=True):
            button.setToolTip(label if collapsed else "")
        self._refresh_icons()
        self.collapsed_changed.emit(collapsed)

    def set_labels(self, labels: list[str]) -> None:
        """换界面语言：只换文字，选中项与折叠状态不动。"""
        self._items = [(icon, label) for (icon, _old), label in zip(self._items, labels,
                                                                     strict=True)]
        for button, label in zip(self.buttons, labels, strict=True):
            button.setAccessibleName(label)
            button.setToolTip(label if self._collapsed else "")
        self._refresh_texts()

    # ---------- 外观 ----------
    def set_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self._indicator.set_color(tokens.accent)
        self._refresh_icons()

    def _refresh_texts(self) -> None:
        show = not self._collapsed
        for button, (_icon, label) in zip(self.buttons, self._items, strict=True):
            button.setText(f"  {label}" if show else "")

    def _refresh_icons(self) -> None:
        t = self._tokens
        ratio = self.devicePixelRatioF()
        for i, (button, (name, _label)) in enumerate(zip(self.buttons, self._items,
                                                         strict=True)):
            color = t.text if i == self._index else t.dim
            button.setIcon(icons.icon(name, color, 18, 1.8, ratio))
            button.setIconSize(QSize(18, 18))
        self.toggle_button.setIcon(icons.icon("expand" if self._collapsed else "collapse",
                                              t.dim, 18, 1.8, ratio))

    def _indicator_y(self) -> int:
        if not self.buttons:
            return 0
        geo: QRect = self.buttons[self._index].geometry()
        if geo.height() <= 0:                   # 还没布局：按固定行高推算
            return self._index * (ITEM_HEIGHT + ITEM_GAP) + (ITEM_HEIGHT - INDICATOR_HEIGHT) // 2
        return geo.y() + (geo.height() - INDICATOR_HEIGHT) // 2

    def _place_indicator(self, animate: bool) -> None:
        target = self._indicator_y()
        self._anim.stop()
        if animate and self.isVisible():
            self._anim.setStartValue(self._indicator._get_y())
            self._anim.setEndValue(target)
            self._anim.start()
        else:
            self._indicator._set_y(target)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._anim.state() != QPropertyAnimation.State.Running:
            self._place_indicator(animate=False)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._place_indicator(animate=False)
