"""左侧边栏：页签（可分组）+ 选中指示条（滑动动画）+ 折叠成只剩图标。

折叠按钮放在标题栏最左边（`window.TitleBar`），这里只管自己的宽度。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .. import icons
from ..theme import Tokens

EXPANDED_WIDTH = 208
COLLAPSED_WIDTH = 64
ITEM_HEIGHT = 30
ITEM_GAP = 2
GROUP_HEIGHT = 30              # 分组那一行：标题上下居中；折叠时画一条分隔线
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


class _GroupHeader(QLabel):
    """分组标题：展开时是小号灰字，折叠时只剩一条细线。高度不变，下面的项不跳。"""

    clicked = Signal()

    def __init__(self, text: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("NavGroup")
        self.shut = False
        self.foldable = True
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(GROUP_HEIGHT)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.title = text
        self._line = QColor()

    def show_title(self, show: bool, line: str) -> None:
        self._line = QColor(line)
        arrow = "▸ " if self.shut else "▾ "
        self.setText(arrow + self.title if show else "")
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.text():
            self.clicked.emit()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self.text():
            painter = QPainter(self)
            painter.fillRect(QRect(10, self.height() // 2, self.width() - 20, 1), self._line)
            painter.end()


class Sidebar(QWidget):
    """`current_changed(index)`：点了某一项。`collapsed_changed(bool)`：折叠状态变了。"""

    current_changed = Signal(int)
    collapsed_changed = Signal(bool)
    shut_changed = Signal(str)          # 折起来的分组（起始项序号，逗号分隔），给设置存

    def __init__(self, items: Sequence[tuple[str, str]], tokens: Tokens,
                 collapsed: bool = False, parent: QWidget | None = None,
                 groups: Mapping[int, str] | None = None, shut: str = "") -> None:
        """`items`：[(图标名, 已翻译的文案), ...]；`groups`：{插在第几项前: 已翻译的标题}。"""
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
        outer.setContentsMargins(10, 10, 3, 12)       # 右边那条缝给滚动条，贴着侧边栏的边
        outer.setSpacing(0)

        self._list = QWidget(self)
        list_layout = QVBoxLayout(self._list)
        list_layout.setContentsMargins(0, 0, 3, 0)
        list_layout.setSpacing(ITEM_GAP)
        self.buttons: list[QPushButton] = []
        self.headers: dict[int, _GroupHeader] = {}
        for index, (_icon, label) in enumerate(self._items):
            title = (groups or {}).get(index)
            if title:
                header = _GroupHeader(title, self._list)
                header.shut = (shut.strip() == "all"          # 全新安装：分组一律先收着
                               or str(index) in {x.strip() for x in shut.split(",")})
                header.clicked.connect(lambda i=index: self._fold(i))
                self.headers[index] = header
                list_layout.addWidget(header)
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
        # 小屏幕上装不下时滚轮往下翻；装得下时看不出区别
        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("NavScroll")
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidget(self._list)
        outer.addWidget(self._scroll, 1)
        self._show_scrollbar(False)

        self._indicator = _Indicator(self._list, tokens.accent)
        self._indicator.raise_()
        self._anim = QPropertyAnimation(self._indicator, b"pos_y", self)
        self._anim.setDuration(ANIM_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._width_anim = QPropertyAnimation(self, b"minimumWidth", self)
        self._width_anim.setDuration(ANIM_MS)
        self._width_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._width_anim2 = QPropertyAnimation(self, b"maximumWidth", self)
        self._width_anim2.setDuration(ANIM_MS)
        self._width_anim2.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._width_anim2.finished.connect(self._refresh_texts)

        self._refresh_texts()
        self._refresh_icons()
        self._apply_folds()
        self._place_indicator(animate=False)

    # ---------- 分组折叠 ----------
    def _members(self, header: int) -> range:
        later = [i for i in self.headers if i > header]
        return range(header, min(later) if later else len(self.buttons))

    def _fold(self, header: int, shut: bool | None = None) -> None:
        item = self.headers[header]
        item.shut = (not item.shut) if shut is None else shut
        self._apply_folds()
        self.shut_changed.emit(",".join(str(i) for i, h in self.headers.items() if h.shut))

    def open_only(self, index: int) -> None:
        """只让 `index` 所在的分组展开，别的都收起来（引导一步步往下走用）。"""
        for header, item in self.headers.items():
            item.shut = index not in self._members(header)
        self._apply_folds()
        self.shut_changed.emit(",".join(str(i) for i, h in self.headers.items() if h.shut))

    def _apply_folds(self) -> None:
        """折起来的分组里的页签藏掉；图标模式（窄栏）不折，不然看不到图标。"""
        for header, item in self.headers.items():
            hide = item.shut and not self._collapsed
            for i in self._members(header):
                self.buttons[i].setVisible(not hide)
        self._refresh_texts()
        QTimer.singleShot(0, lambda: self._place_indicator(animate=False))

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
        for header, item in self.headers.items():          # 跳到折起来的分组里：先展开
            if item.shut and index in self._members(header):
                self._fold(header, False)
        for i, button in enumerate(self.buttons):
            button.setProperty("active", "true" if i == index else "false")
            style = button.style()
            style.unpolish(button)
            style.polish(button)
        self._refresh_icons()
        self._place_indicator(animate)
        self._reveal_current()

    def _reveal_current(self) -> None:
        """热键、状态点跳页时，把选中的那一项滚进可见处。"""
        if self.isVisible():
            self._scroll.ensureWidgetVisible(self.buttons[self._index], 0, GROUP_HEIGHT)

    def _show_scrollbar(self, show: bool) -> None:
        """滚动条只在鼠标进了侧边栏时露出来；位置一直留着，按钮不跟着挪。"""
        bar = self._scroll.verticalScrollBar()
        bar.setProperty("shown", "true" if show else "false")
        bar.style().unpolish(bar)
        bar.style().polish(bar)

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self._show_scrollbar(True)

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._show_scrollbar(False)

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
        self._apply_folds()                 # 窄栏全显示图标；变回宽栏时按记住的折叠重新收起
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

    def set_labels(self, labels: list[str], groups: Mapping[int, str] | None = None) -> None:
        """换界面语言：只换文字，选中项与折叠状态不动。"""
        for index, title in (groups or {}).items():
            if index in self.headers:
                self.headers[index].title = title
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
        self._refresh_texts()

    def _refresh_texts(self) -> None:
        show = not self._collapsed
        for button, (_icon, label) in zip(self.buttons, self._items, strict=True):
            # 按钮把单个 & 当快捷键记号吞掉，标题里的要写成两个
            button.setText("  " + label.replace("&", "&&") if show else "")
        for header in self.headers.values():
            header.show_title(show, self._tokens.border)

    def _refresh_icons(self) -> None:
        t = self._tokens
        ratio = self.devicePixelRatioF()
        for i, (button, (name, _label)) in enumerate(zip(self.buttons, self._items,
                                                         strict=True)):
            color = t.text if i == self._index else t.dim
            button.setIcon(icons.icon(name, color, 18, 1.8, ratio))
            button.setIconSize(QSize(18, 18))

    def _indicator_y(self) -> int:
        if not self.buttons:
            return 0
        button = self.buttons[self._index]
        if button.isHidden():                   # 所在分组折起来了：蓝条留在分组标题上
            owners = [i for i in self.headers if i <= self._index]
            if owners:
                head: QRect = self.headers[max(owners)].geometry()
                if head.height() > 0:
                    return head.y() + (head.height() - INDICATOR_HEIGHT) // 2
        geo: QRect = button.geometry()
        if geo.height() <= 0:                   # 还没布局：按固定行高推算
            above = sum(GROUP_HEIGHT + ITEM_GAP for i in self.headers if i <= self._index)
            return (above + self._index * (ITEM_HEIGHT + ITEM_GAP)
                    + (ITEM_HEIGHT - INDICATOR_HEIGHT) // 2)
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
