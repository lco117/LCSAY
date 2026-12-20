"""多人句的手动标记：切出来的段一段一行 —— 听、点「这是谁？」，选完就生效。"""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from ...history_store import RATE
from ...i18n import tr
from .common import text_label
from .hub import Hub
from .player import PlayButton


def listed_parts(parts: list[dict]) -> list[int]:
    """要列出来的段：单人段，加上已经标过名字的重叠段。"""
    return [i for i, p in enumerate(parts) if p["kind"] == "voice" or p.get("person")]


class SegmentList(QWidget):
    def __init__(self, hub: Hub, session: str, line: dict,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub, self.session, self.line = hub, session, line
        self.pickers: dict[int, QPushButton] = {}
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 4, 0, 0)
        column.setSpacing(6)
        for index in listed_parts(line["parts"]):
            column.addWidget(self._row(index))

    def _row(self, index: int) -> QWidget:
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
        return card

    def open_menu(self, index: int):
        pick = self.pickers[index]
        current = self.line["parts"][index].get("person")
        return self.hub.person_menu(
            pick, self.session, current,
            lambda choice, name="": self.choose(index, choice, name),
            pick.mapToGlobal(QPoint(0, pick.height())), self.line.get("ts"))

    def choose(self, index: int, choice: int | None, name: str = "") -> None:
        if choice != self.line["parts"][index].get("person"):
            self.hub.assign(self.line["id"], choice, index, name)
