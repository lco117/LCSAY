"""打字框的快捷输入：`@`（或词首的 `:`）挑房间里的人名，开头打 `/` 挑常用语。

名单浮在打字框旁边，不抢焦点：光标一直在框里，接着打字就是筛选。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QLabel, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from ...i18n import tr
from .finder import pinyin_keys

NAME, PHRASE = "name", "phrase"
QUERY_MAX = 24              # 触发符后面打了这么多字还没挑，就不是在找人
ROWS = 6                    # 一次看得到几条，多的滚动
WIDTH = 300
GAP = 6                     # 名单和打字框之间


@dataclass(frozen=True)
class Token:
    """正在打的那一小段：`mark` 是触发符，`start` 是它的位置，`query` 是后面的字。"""

    kind: str
    mark: str
    start: int
    query: str


def token_at(text: str, cursor: int) -> Token | None:
    """光标前面是不是正在找人名或常用语。"""
    before = text[:cursor]
    if before.startswith(("/", "／")):
        return Token(PHRASE, "/", 0, before[1:]) if len(before) <= QUERY_MAX + 1 else None
    for at in range(len(before) - 1, max(-1, len(before) - QUERY_MAX - 2), -1):
        char, prev = before[at], before[at - 1] if at else " "
        if char in "@＠":
            # 前面紧挨着字母数字的是邮箱
            return None if prev.isascii() and prev.isalnum() else Token(
                NAME, "@", at, before[at + 1:])
        if char in ":：" and prev.isspace():       # 句子中间的冒号、8:30 都不算
            return Token(NAME, ":", at, before[at + 1:])
    return None


def pick(items: Sequence[str], query: str) -> list[str]:
    """按打的字筛：开头对上的在前，再是中间对上的，最后是拼音。顺序其余不变。"""
    word = query.strip().casefold()
    if not word:
        return list(items)
    ranked: list[tuple[int, int, str]] = []
    for index, item in enumerate(items):
        name = item.casefold()
        if name.startswith(word):
            ranked.append((0, index, item))
        elif word in name:
            ranked.append((1, index, item))
        elif word.isascii() and any(key.startswith(word) for key in pinyin_keys(item)):
            ranked.append((2, index, item))
    return [item for _rank, _index, item in sorted(ranked)]


class SuggestList(QFrame):
    """浮着的名单。`picked(第几条)`：鼠标点了一条。键盘由打字框转过来。"""

    picked = Signal(int)

    def __init__(self, owner: QWidget) -> None:
        super().__init__(owner, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        box = QFrame(self)
        box.setObjectName("Suggest")
        outer.addWidget(box)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(5, 5, 5, 5)
        self._rows = layout
        layout.setSpacing(3)
        self.list = QListWidget(box)
        self.list.setObjectName("SuggestList")
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setUniformItemSizes(True)
        self.list.itemClicked.connect(lambda item: self.picked.emit(self.list.row(item)))
        layout.addWidget(self.list)
        self.note = QLabel(box)
        self.note.setProperty("role", "hint")
        self.note.setWordWrap(True)
        self.note.setContentsMargins(7, 1, 7, 2)
        layout.addWidget(self.note)
        self.setFixedWidth(WIDTH)

    def count(self) -> int:
        return self.list.count()

    def fill(self, items: Sequence[str], note: str = "") -> None:
        """`items` 空着时只显示 `note`，说明为什么没得挑。"""
        self.list.clear()
        for text in items:
            item = QListWidgetItem(" ".join(text.split()))
            item.setToolTip(text)
            self.list.addItem(item)
        self.list.setVisible(bool(items))
        if items:
            self.list.setCurrentRow(0)
            self.list.ensurePolished()
            height = max(24, self.list.sizeHintForRow(0))
            self.list.setFixedHeight(height * min(ROWS, len(items)) + 2)
        self.note.setText(note or tr("Tab 或回车选中 · ↑↓ 或 W S 移动"))
        for layout in (self._rows, self.layout()):
            if layout is not None:              # 不等下一轮事件：接着就要按高度摆位置
                layout.invalidate()
                layout.activate()
        self.resize(WIDTH, self.sizeHint().height())

    def move_by(self, step: int) -> None:
        if self.count():
            self.list.setCurrentRow((self.list.currentRow() + step) % self.count())

    def place(self, anchor: QWidget, x: int, above: bool) -> None:
        """贴着打字框；想放的那边放不下就换一边，左右不出屏幕。"""
        top = anchor.mapToGlobal(QPoint(x, 0))
        bottom = anchor.mapToGlobal(QPoint(x, anchor.height()))
        screen = QGuiApplication.screenAt(top) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        high, low = top.y() - self.height() - GAP, bottom.y() + GAP
        if above:
            y = high if high >= area.top() else low
        else:
            y = low if low + self.height() <= area.bottom() else high
        left = min(max(top.x(), area.left()), area.right() - self.width())
        self.move(left, y)
