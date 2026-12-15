"""能打字筛选的下拉列表：长清单（语言、房间名单）不用再一行行翻。

弹层是 `Qt.Popup` 顶层小窗，和普通下拉一样会被 VR 里的窗口镜像拼进画面。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QKeyEvent
from PySide6.QtWidgets import (
    QFrame,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...settings import BUILTIN_LANG_NAMES, ISO_BY_CODE, LANG_LABELS
from .controls import Combo

#: 各语言自己的写法：按它搜也要搜得到
NATIVE_NAMES = {
    "zh": "中文 汉语", "zh-Hant": "繁體中文 正體中文", "en": "English", "ja": "日本語",
    "ko": "한국어",
    "es": "Español", "fr": "Français", "de": "Deutsch", "ru": "Русский", "pt": "Português",
    "it": "Italiano", "th": "ไทย", "vi": "Tiếng Việt", "id": "Bahasa Indonesia", "ar": "العربية",
    "tr": "Türkçe", "pl": "Polski", "nl": "Nederlands", "uk": "Українська", "hi": "हिन्दी",
}
LIST_ROWS = 12                 # 最多露这么多行，更多的靠滚动或打字
MIN_WIDTH = 220


def language_words(code: object) -> str:
    """这门语言所有叫得出的名字：代码、中文名、界面语言里的名字、英文名、本名。"""
    key = str(code or "")
    chinese = LANG_LABELS.get(key, "")
    english, iso_chinese = ISO_BY_CODE.get(key, ("", ""))
    words = [key, chinese, tr(chinese) if chinese else "", BUILTIN_LANG_NAMES.get(key, ""),
             english, iso_chinese, NATIVE_NAMES.get(key, "")]
    if key == "auto":
        words += ["auto", "自动", tr("自动")]
    return " ".join(words)


class SearchPopup(QFrame):
    """上面一个搜索框，下面是清单。选中后发 `picked(原清单里的下标)` 并关掉。"""

    picked = Signal(int)

    def __init__(self, items: Sequence[tuple[str, str]], parent: QWidget | None = None,
                 current: int = -1) -> None:
        """`items`：[(显示的字, 额外可搜的字)]。"""
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("SearchPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        # 顶层弹层的样式表背景在个别机器上画不出来，会露出系统浅色底，浅色字就看不见了
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        column = QVBoxLayout(self)
        column.setContentsMargins(6, 6, 6, 6)
        column.setSpacing(6)
        self.edit = QLineEdit(self)
        self.edit.setPlaceholderText(tr("输入搜索"))
        self.edit.setClearButtonEnabled(True)
        self.list = QListWidget(self)
        from ..theme import current_tokens
        _t = current_tokens()
        for _w in (self, self.list, self.list.viewport()):      # 调色板兜底，见 harden_popup
            _p = _w.palette()
            for _r in (_p.ColorRole.Base, _p.ColorRole.Window):
                _p.setColor(_r, QColor(_t.surface))
            _p.setColor(_p.ColorRole.Text, QColor(_t.text))
            _w.setPalette(_p)
            _w.setAutoFillBackground(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setUniformItemSizes(True)
        column.addWidget(self.edit)
        column.addWidget(self.list)
        self._words: list[str] = []
        for index, (label, extra) in enumerate(items):
            item = QListWidgetItem(label, self.list)
            item.setData(Qt.ItemDataRole.UserRole, index)
            self._words.append(f"{label} {extra}".casefold())
        if 0 <= current < len(items):
            self.list.setCurrentRow(current)
        self.edit.textChanged.connect(self.filter)
        self.edit.returnPressed.connect(self._accept)
        self.edit.installEventFilter(self)
        self.list.itemClicked.connect(lambda _item: self._accept())

    def filter(self, text: str) -> None:
        """空格分开的几个词都要对得上；筛完选中第一条，回车就能定。"""
        words = text.casefold().split()
        first = -1
        for row in range(self.list.count()):
            hit = all(word in self._words[row] for word in words)
            self.list.item(row).setHidden(not hit)
            if hit and first < 0:
                first = row
        self.list.setCurrentRow(first)

    def visible_labels(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())
                if not self.list.item(i).isHidden()]

    def _accept(self) -> None:
        item = self.list.currentItem()
        if item is None or item.isHidden():
            return
        index = int(item.data(Qt.ItemDataRole.UserRole))
        self.close()
        self.picked.emit(index)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.edit and event.type() == QEvent.Type.KeyPress:
            assert isinstance(event, QKeyEvent)
            if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_PageUp,
                               Qt.Key.Key_PageDown):
                self.list.keyPressEvent(event)          # 焦点留在搜索框，方向键照样能挑
                return True
        return False

    def open_at(self, below: QPoint, above: int, width: int) -> None:
        """`below`：锚点左下角（全局坐标）；下面放不下就翻到 `above` 这条线上面。"""
        row = max(24, self.list.sizeHintForRow(0))
        self.list.setFixedHeight(row * min(LIST_ROWS, max(1, self.list.count())) + 4)
        widest = self.list.sizeHintForColumn(0) + 48
        self.setFixedWidth(max(MIN_WIDTH, width, min(widest, 420)))
        self.adjustSize()
        screen = QGuiApplication.screenAt(below) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        x = max(area.left(), min(below.x(), area.right() - self.width()))
        y = below.y()
        if y + self.height() > area.bottom():
            y = max(area.top(), above - self.height())
        self.move(x, y)
        self.show()
        # Windows 上 Qt 的弹层不拿系统的键盘焦点：按键 Qt 会转给它，输入法却还跟着主窗口，
        # 打不出中文。显式激活一下。
        self.activateWindow()
        self.edit.setFocus()
        item = self.list.currentItem()
        if item is not None:
            self.list.scrollToItem(item, QListWidget.ScrollHint.PositionAtCenter)


class SearchCombo(Combo):
    """外观和普通下拉一样，展开时带搜索框。默认按语言的各种叫法搜。"""

    def __init__(self, parent: QWidget | None = None,
                 words: Callable[[Any], str] = language_words) -> None:
        super().__init__(parent)
        self._words = words
        self.popup: SearchPopup | None = None

    def showPopup(self) -> None:
        self.hidePopup()
        items = [(self.itemText(i), self._words(self.itemData(i))) for i in range(self.count())]
        popup = SearchPopup(items, self, self.currentIndex())
        popup.picked.connect(self._pick)
        popup.destroyed.connect(self._forget)
        self.popup = popup
        popup.open_at(self.mapToGlobal(QPoint(0, self.height() + 2)),
                      self.mapToGlobal(QPoint(0, -2)).y(), self.width())

    def hidePopup(self) -> None:
        popup, self.popup = self.popup, None
        if popup is not None:
            popup.close()
        super().hidePopup()

    def _forget(self) -> None:
        self.popup = None

    def _pick(self, index: int) -> None:
        self.popup = None
        self.setCurrentIndex(index)
        self.activated.emit(index)
