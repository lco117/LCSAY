"""多人句的手动标记：切出来的段一段一行 —— 听、点「这是谁？」，选完就生效。"""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from ...history_store import RATE
from ...i18n import tr
from ...speakers import AssignResult
from .common import text_label
from .hub import Hub
from .player import PlayButton

#: 手动标记没能记住声音时告诉用户为什么
NOT_LEARNED = {
    "multi": "已标记；这段不止一个人在说，没记这个声音",
    "short": "已标记；人声不足 1.5 秒，没记这个声音",
    "noaudio": "已标记；没有保存录音，没记这个声音",
    "nomodel": "已标记；识别模型没下载，没记这个声音",
}


def listed_parts(parts: list[dict]) -> list[int]:
    """要列出来的段：单人段，加上已经标过名字的重叠段。"""
    return [i for i, p in enumerate(parts) if p["kind"] == "voice" or p.get("person")]


def mark_text(result: AssignResult) -> str:
    if result.person is None:
        return tr("已取消标记")
    text = tr("已标记，并记住了这个声音") if result.enriched else tr(
        NOT_LEARNED.get(result.why, "已标记"))
    if result.backfilled:
        text += " · " + tr("顺带认出了 {n} 句", n=result.backfilled)
    return text


def mark_note(hub: Hub, result: AssignResult, parent: QWidget) -> QWidget:
    """标完之后挂在那一句（段）底下的一行：说清楚做了什么，旁边能撤销。"""
    holder = QWidget(parent)
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(8)
    label = text_label(mark_text(result), "ok", holder, wrap=True)
    label.setObjectName("MarkNote")
    label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    row.addWidget(label, 1)
    undo = QPushButton(tr("撤销"), holder)
    undo.setObjectName("MarkUndo")
    undo.setProperty("kind", "link")
    undo.setCursor(Qt.CursorShape.PointingHandCursor)
    undo.clicked.connect(lambda: hub.undo(result))
    row.addWidget(undo)
    return holder


class SegmentList(QWidget):
    """`marks`：这一场里刚做的标记，`(句号, 段下标) → 结果`。"""

    def __init__(self, hub: Hub, session: str, line: dict,
                 marks: dict[tuple[int, int | None], AssignResult],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub, self.session, self.line = hub, session, line
        self.pickers: dict[int, QPushButton] = {}
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 4, 0, 0)
        column.setSpacing(6)
        for index in listed_parts(line["parts"]):
            column.addWidget(self._row(index, marks.get((line["id"], index))))

    def _row(self, index: int, mark: AssignResult | None) -> QWidget:
        part, number = self.line["parts"][index], self.line["id"]
        store = self.hub.store
        person = store.person(part["person"]) if store and part.get("person") else None
        name, color = self.hub.look(person)
        start, stop = part["s"], part["e"]

        card = QFrame(self)
        card.setProperty("role", "segment")
        column = QVBoxLayout(card)
        column.setContentsMargins(8, 6, 8, 6)
        column.setSpacing(2)
        row = QHBoxLayout()
        row.setSpacing(8)
        key = ("seg", number, start, stop)
        row.addWidget(PlayButton(
            self.hub.bar, key,
            lambda: self.hub.play_range(number, start, stop, name or tr("未标记"), key),
            tr("试听"), card))
        texts = QVBoxLayout()
        texts.setSpacing(0)
        said = part.get("text") or tr("（这段没认出文字）")
        texts.addWidget(text_label(said, "body", card, wrap=True))
        texts.addWidget(text_label(f"{(stop - start) / RATE:.1f} s", "dim", card))
        row.addLayout(texts, 1)
        pick = QPushButton((name or tr("这是谁？")).replace("&", "&&") + "  ▾", card)
        pick.setProperty("kind", "chip")
        pick.setCursor(Qt.CursorShape.PointingHandCursor)
        if name:
            pick.setStyleSheet(f"color: {color}; border-color: {color};")
        pick.clicked.connect(lambda: self.open_menu(index))
        self.pickers[index] = pick
        row.addWidget(pick, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(row)
        if mark is not None:
            column.addWidget(mark_note(self.hub, mark, card))
        return card

    def open_menu(self, index: int):
        pick = self.pickers[index]
        current = self.line["parts"][index].get("person")
        return self.hub.person_menu(
            pick, self.session, current,
            lambda choice: self.choose(index, choice),
            pick.mapToGlobal(QPoint(0, pick.height())))

    def choose(self, index: int, choice: int | None) -> None:
        if choice != self.line["parts"][index].get("person"):
            self.hub.assign(self.line["id"], choice, index)
