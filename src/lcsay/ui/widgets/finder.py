"""全局设置搜索：Ctrl+K 或点标题栏的搜索框，打几个字就跳到那一项，或直接执行一个操作。

目录不用手写：打开时把各设置页上现成的控件扫一遍（卡片标题、行标签、开关、按钮），
所以新加的设置自动搜得到，文字也总是当前界面语言。说明文字、「?」里的话和下拉选项
只用来匹配，不显示。中文界面还能按拼音或首字母搜。

它是主窗口里的一层，不是独立弹窗：输入法跟着主窗口走，VR 里的窗口镜像也照样拼得进去。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache

import shiboken6
from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QRect,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from .. import icons
from ..theme import current_tokens
from .controls import HelpDot, ToggleSwitch

log = logging.getLogger("ui.finder")

WIDTH = 600
ROW_H = 38
ROWS = 9                        # 最多露这么多行，更多的滚动看
MAX_HITS = 60
MAX_OPTIONS = 40                # 下拉选项多过这个数（语言清单）就不拿来匹配，否则一搜全是它
FLASH_MS = 1600
#: 这些按钮不是设置项：分段选择的一格、标签上的叉、折叠标题
_SKIP_BUTTONS = frozenset({"segment", "drop", "section", "chip"})
#: 用户自己的内容（热词标签、插件列表）不进目录
_SKIP_FRAMES = frozenset({"word", "plug", "plugcard"})


@dataclass(frozen=True)
class Entry:
    title: str
    page: str                               # 页面键
    icon: str
    path: str                               # 「页面 › 卡片」，显示在右边
    extra: str = ""                         # 只用来匹配的字
    target: QWidget | None = field(default=None, compare=False)
    #: 有它就是「操作」：选中直接执行，不跳页面
    run: Callable[[], object] | None = field(default=None, compare=False)


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


@lru_cache(maxsize=2048)
def pinyin_keys(text: str) -> tuple[str, str]:
    """(全拼, 首字母)；没有汉字就是空串。"""
    if not _has_cjk(text):
        return "", ""
    from pypinyin import lazy_pinyin

    parts = [part.casefold() for part in lazy_pinyin(text)]
    return "".join(parts).replace(" ", ""), "".join(part[:1] for part in parts if part.strip())


def _warm_pinyin(titles: list[str]) -> None:
    """后台先把拼音备好：第一次载入字典要半秒多，别等打到第二个字母时卡住界面。"""
    def work() -> None:
        try:
            for title in titles:
                pinyin_keys(title)
        except Exception as exc:                # noqa: BLE001 - 备不好就搜的时候现算
            log.info("预备拼音失败：%s", exc)

    if any(_has_cjk(title) for title in titles):
        threading.Thread(target=work, name="finder-pinyin", daemon=True).start()


def score(entry: Entry, words: Sequence[str]) -> int:
    """越小越靠前；-1 = 对不上。每个词都要在某处出现。"""
    title = entry.title.casefold()
    path, extra = entry.path.casefold(), entry.extra.casefold()
    total = 0
    for word in words:
        if title == word:
            total += 0
        elif title.startswith(word):
            total += 1
        elif word in title:
            total += 2
        elif word.isascii() and len(word) > 1 and any(
                word in key for key in pinyin_keys(entry.title)):
            total += 3
        elif word in path:
            total += 4
        elif word in extra:
            total += 6
        else:
            return -1
    return total * 2 + (0 if entry.target is None else 1)     # 同样对得上时页面和操作排在前


def search(entries: Iterable[Entry], text: str) -> list[Entry]:
    words = text.casefold().split()
    if not words:
        return [entry for entry in entries if entry.target is None and entry.run is None]
    ranked = [(score(entry, words), index, entry) for index, entry in enumerate(entries)]
    return [entry for rank, _i, entry in sorted((r for r in ranked if r[0] >= 0),
                                                key=lambda r: r[:2])][:MAX_HITS]


# ---------- 扫页面 ----------
def _card_of(widget: QWidget, stop: QWidget) -> QFrame | None:
    """它所在的卡片；在用户内容里的返回 None。"""
    found: QFrame | None = None
    at: QWidget | None = widget
    while at is not None and at is not stop:
        role = at.property("role")
        if role in _SKIP_FRAMES:
            return None
        if role == "card" and found is None and isinstance(at, QFrame):
            found = at
        at = at.parentWidget()
    return found


def _card_title(card: QFrame) -> str:
    for label in card.findChildren(QLabel):
        if label.property("role") in ("h2", "h3"):
            return label.text()
    return ""


def _row_words(row: QWidget, card: QFrame) -> str:
    """同一行里「?」的说明和下拉选项。按网格的行号找：页面没显示过时坐标都是 0，量不准。"""
    words = [dot.accessibleName() for dot in row.findChildren(HelpDot)]
    for grid in card.findChildren(QGridLayout):
        at = grid.indexOf(row)
        if at < 0:
            continue
        line = grid.getItemPosition(at)[0]      # type: ignore[index]
        for column in range(1, grid.columnCount()):
            item = grid.itemAtPosition(line, column)
            cell = item.widget() if item is not None else None
            if cell is None or cell is row:
                continue
            combos = [cell] if isinstance(cell, QComboBox) else cell.findChildren(QComboBox)
            for combo in combos:
                if combo.count() <= MAX_OPTIONS:
                    words += [combo.itemText(i) for i in range(combo.count())]
        break
    return " ".join(words)


def scan(page: QWidget, key: str, icon: str, label: str) -> list[Entry]:
    """一页上能搜的条目，按出现的先后。"""
    found: list[Entry] = []
    seen: dict[tuple[str, int], int] = {}       # (名字, 卡片) → 在 found 里第几个
    titles: dict[int, str] = {}
    hints: dict[int, list[str]] = {}
    cards = [w for w in page.findChildren(QFrame) if w.property("role") == "card"]
    for card in cards:
        titles[id(card)] = _card_title(card)
        hints[id(card)] = [w.text() for w in card.findChildren(QLabel)
                           if w.property("role") == "hint"]
        tip = getattr(card, "title_tip", None)
        if tip is not None:
            hints[id(card)].append(tip.accessibleName())
        if titles[id(card)] and titles[id(card)] != label:      # 和页面同名的，页面那条就够了
            found.append(Entry(titles[id(card)], key, icon, label,
                               " ".join(hints[id(card)]), card))
            seen[(titles[id(card)], id(card))] = len(found) - 1

    def add(text: str, widget: QWidget, row: QWidget) -> None:
        text = " ".join(text.split())
        card = _card_of(widget, page)
        if card is None or len(text) < 2 or not any(ch.isalpha() for ch in text):
            return
        at = seen.get((text, id(card)))
        if at is not None:
            # 一张卡片里有重名的（本地和阿里云各有一个「识别模型」）：留现在显示着的那个
            old = found[at].target
            if old is None or old.isVisibleTo(page) or not row.isVisibleTo(page):
                return
        title = titles.get(id(card), "")
        path = f"{label} › {title}" if title else label
        entry = Entry(text, key, icon, path, _row_words(row, card), row)
        if at is not None:
            found[at] = entry
            return
        seen[(text, id(card))] = len(found)
        found.append(entry)

    for text_label in page.findChildren(QLabel):
        if text_label.property("rowLabel"):
            holder = text_label.parentWidget()
            add(text_label.text(), text_label, holder if holder is not None else text_label)
    for switch in page.findChildren(ToggleSwitch):
        holder = switch.parentWidget()
        inside = holder is not None and holder.property("role") != "card" and holder is not page
        # 「开关 + ?」装在一个小盒子里：整行一起标出来，「?」里的话也算进去
        row = holder if inside and holder is not None and holder.findChild(HelpDot) else switch
        add(switch.text(), switch, row)
    for button in page.findChildren(QPushButton):
        if button.property("kind") not in _SKIP_BUTTONS:
            add(button.text().replace("&&", "&"), button, button)
    return found


# ---------- 跳过去之后标出来 ----------
class RowFlash(QWidget):
    """目标那一行外面一圈主题色，慢慢淡掉。不挡鼠标，放完自己删掉。"""

    PAD = 6

    def __init__(self, target: QWidget, inner: QWidget) -> None:
        super().__init__(inner)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._strength = 1.0
        self.setGeometry(self.area(target, inner))
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(FLASH_MS)
        self._anim.setStartValue(1.0)
        self._anim.setKeyValueAt(0.55, 1.0)
        self._anim.setEndValue(0.0)
        self._anim.setEasingCurve(QEasingCurve.Type.OutQuad)
        self._anim.valueChanged.connect(self._step)
        self._anim.finished.connect(self.deleteLater)
        self.show()
        self.raise_()
        self._anim.start()

    @classmethod
    def area(cls, target: QWidget, inner: QWidget) -> QRect:
        """目标在页面里的范围；一行设置横着拉满整张卡片，不只圈标签那一小截。"""
        rect = QRect(target.mapTo(inner, target.rect().topLeft()), target.size())
        if target.property("role") == "card":
            return rect
        card = _card_of(target, inner)
        if card is not None:
            left = card.mapTo(inner, card.rect().topLeft()).x()
            rect.setLeft(left + 20)
            rect.setWidth(card.width() - 40)
        # 卡片左右留白 20，圈往外放 PAD，不压到卡片边
        return rect.adjusted(-cls.PAD - 4, -cls.PAD, cls.PAD + 4, cls.PAD)

    def _step(self, value: object) -> None:
        self._strength = float(value)           # type: ignore[arg-type]
        self.update()

    def paintEvent(self, _event) -> None:
        color = QColor(current_tokens().accent)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fill, edge = QColor(color), QColor(color)
        fill.setAlphaF(0.12 * self._strength)
        edge.setAlphaF(0.9 * self._strength)
        painter.setPen(QPen(edge, 1.5))
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 9, 9)
        painter.end()


# ---------- 搜索层 ----------
class _HitDelegate(QStyledItemDelegate):
    """一行：页面图标 + 名字，右边灰字写在哪一页哪张卡片。"""

    def sizeHint(self, _option: QStyleOptionViewItem,
                 _index: QModelIndex | QPersistentModelIndex) -> QSize:
        return QSize(0, ROW_H)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex | QPersistentModelIndex) -> None:
        entry = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(entry, Entry):
            return
        t = current_tokens()
        box = option.rect
        picked = bool(option.state & QStyle.StateFlag.State_Selected)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if picked:
            painter.setPen(Qt.PenStyle.NoPen)
            soft = QColor(t.accent)
            soft.setAlphaF(0.16)
            painter.setBrush(soft)
            painter.drawRoundedRect(QRectF(box).adjusted(0, 1, 0, -1), 8, 8)
        ratio = painter.device().devicePixelRatioF()
        glyph = icons.pixmap(entry.icon, t.accent if picked else t.dim, 16, 1.8, ratio)
        painter.drawPixmap(box.left() + 12, box.center().y() - 7, glyph)
        inner = box.adjusted(40, 0, -12, 0)
        middle = Qt.AlignmentFlag.AlignVCenter
        font = option.font
        font.setPixelSize(13)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        path = entry.path if entry.path != entry.title else ""
        side = min(metrics.horizontalAdvance(path) + 2, inner.width() // 2) if path else 0
        if side:
            painter.setPen(QColor(t.dim))
            painter.drawText(inner, int(middle | Qt.AlignmentFlag.AlignRight),
                             metrics.elidedText(path, Qt.TextElideMode.ElideRight, side))
        font.setPixelSize(14)
        painter.setFont(font)
        painter.setPen(QColor(t.text))
        room = inner.width() - side - 16
        painter.drawText(inner, int(middle | Qt.AlignmentFlag.AlignLeft),
                         painter.fontMetrics().elidedText(
                             entry.title, Qt.TextElideMode.ElideRight, room))
        painter.restore()


class Finder(QWidget):
    """盖在主窗口内容上的一层：上面输入框，下面结果。点空白处或 Esc 收起。"""

    picked = Signal(object)                 # Entry

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._entries: list[Entry] = []
        #: 结果最后再加一条什么（拿同样的字去别处搜）；返回 None 就不加
        self.last: Callable[[str], Entry | None] = lambda _text: None
        self.box = QFrame(self)
        self.box.setObjectName("Finder")
        column = QVBoxLayout(self.box)
        column.setContentsMargins(10, 10, 10, 10)
        column.setSpacing(8)
        self.edit = QLineEdit(self.box)
        self.edit.setObjectName("FinderEdit")
        self.edit.setClearButtonEnabled(True)
        self.edit.textChanged.connect(self.refresh)
        self.edit.returnPressed.connect(self.accept_current)
        self.edit.installEventFilter(self)
        column.addWidget(self.edit)
        self.list = QListWidget(self.box)
        self.list.setObjectName("FinderList")
        self.list.setItemDelegate(_HitDelegate(self.list))
        self.list.setUniformItemSizes(True)
        self.list.setMouseTracking(True)
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)    # 焦点一直在输入框里
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.itemEntered.connect(self.list.setCurrentItem)
        self.list.itemClicked.connect(lambda _item: self.accept_current())
        column.addWidget(self.list)
        self.empty = QLabel("", self.box)
        self.empty.setProperty("role", "placeholder")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.empty.setMinimumHeight(ROW_H * 2)
        column.addWidget(self.empty)
        parent.installEventFilter(self)
        self.hide()

    def open_with(self, entries: list[Entry]) -> None:
        self.edit.setPlaceholderText(tr("搜索设置、页面和操作"))
        self.edit.setAccessibleName(tr("搜索设置、页面和操作"))
        self._entries = entries
        _warm_pinyin([entry.title for entry in entries])
        self.edit.blockSignals(True)
        self.edit.clear()
        self.edit.blockSignals(False)
        self._fit()
        self.show()
        self.raise_()
        self.refresh()
        self.edit.setFocus()

    def set_entries(self, entries: list[Entry]) -> None:
        """开着的时候又有页面建好了：换上更全的目录，选中的位置尽量不动。"""
        self._entries = entries
        if self.edit.text().strip():
            self.refresh()

    def refresh(self) -> None:
        text = self.edit.text()
        hits = search(self._entries, text)
        more = self.last(text.strip()) if text.strip() else None
        if more is not None:
            hits.append(more)
        self.list.clear()
        for entry in hits:
            item = QListWidgetItem(entry.title, self.list)
            item.setData(Qt.ItemDataRole.UserRole, entry)
        self.list.setCurrentRow(0 if hits else -1)
        self.list.scrollToTop()
        self.list.setVisible(bool(hits))
        self.empty.setVisible(not hits)
        self.empty.setText("" if hits else tr("没有找到「{query}」", query=text.strip()))
        self.list.setFixedHeight(ROW_H * min(ROWS, max(1, len(hits))) + 2)
        self._fit()

    def hits(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())]

    def accept_current(self) -> None:
        item = self.list.currentItem()
        if item is None:
            return
        entry = item.data(Qt.ItemDataRole.UserRole)
        self.close_finder()
        self.picked.emit(entry)

    def close_finder(self) -> None:
        self.edit.clearFocus()
        self.hide()
        self._entries = []

    def _fit(self) -> None:
        parent = self.parentWidget()
        assert parent is not None
        self.setGeometry(parent.rect())
        width = min(WIDTH, self.width() - 40)
        self.box.setFixedWidth(width)
        layout = self.box.layout()
        assert layout is not None
        layout.activate()
        self.box.resize(width, self.box.sizeHint().height())
        self.box.move((self.width() - width) // 2, max(12, min(64, self.height() // 10)))

    # ---------- 事件 ----------
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.parentWidget():
            if event.type() == QEvent.Type.Resize and self.isVisible():
                self._fit()
            return False
        if watched is self.edit and event.type() == QEvent.Type.KeyPress:
            assert isinstance(event, QKeyEvent)
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self.close_finder()
                return True
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down) and self.list.count():
                step = 1 if key == Qt.Key.Key_Down else -1      # 到头了绕回另一端
                self.list.setCurrentRow((self.list.currentRow() + step) % self.list.count())
                return True
            if key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
                step = ROWS if key == Qt.Key.Key_PageDown else -ROWS
                self.list.setCurrentRow(max(0, min(self.list.count() - 1,
                                                   self.list.currentRow() + step)))
                return True
        return False

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self.box.geometry().contains(event.position().toPoint()):
            self.close_finder()
        event.accept()                          # 底下的界面不响应这一下

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 120 if current_tokens().is_dark else 50))
        painter.end()


def alive(widget: QWidget | None) -> bool:
    return widget is not None and shiboken6.isValid(widget)
