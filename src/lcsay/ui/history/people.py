"""人物列表 + 选中那个人的声纹样本。聊天页右侧面板与声纹库页共用。"""

from __future__ import annotations

import time
from functools import partial

from PySide6.QtCore import QPoint, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ...i18n import tr
from .common import Avatar, ClickFrame, clear_layout, icon_button, restyle, text_label
from .hub import Hub
from .player import PlayButton


class PeopleList(QWidget):
    selected = Signal(int)

    def __init__(self, hub: Hub, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub = hub
        self.current = 0
        self.session = ""
        self._people: list[tuple[dict, str]] = []
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(4)
        self.rows: dict[int, ClickFrame] = {}

    def set_people(self, people: list[tuple[dict, str]], session: str = "") -> None:
        """`people`：[(人物, 副标题)]。"""
        self._people, self.session = people, session
        ids = [person["id"] for person, _sub in people]
        if self.current not in ids:
            self.current = ids[0] if ids else 0
        self._render()

    def _pick(self, pid: int) -> None:
        self.current = pid
        self._render()
        self.selected.emit(pid)

    def _render(self) -> None:
        clear_layout(self.column)
        self.rows = {}
        for person, sub in self._people:
            self.column.addWidget(self._row(person, sub))
        if self.current:
            self._samples(self.current)

    def _row(self, person: dict, sub: str) -> QWidget:
        pid = person["id"]
        name, color = self.hub.look(person)
        frame = ClickFrame("person", self)
        frame.setProperty("active", pid == self.current)
        restyle(frame)
        frame.clicked.connect(lambda: self._pick(pid))
        row = QHBoxLayout(frame)
        row.setContentsMargins(8, 6, 4, 6)
        row.setSpacing(8)
        row.addWidget(Avatar(self.hub.letter(person), color, 28, frame))
        texts = QVBoxLayout()
        texts.setSpacing(0)
        # 都得能换行：长一点就会把整个侧栏撑宽，点右边的按钮时内容横着滚走
        texts.addWidget(text_label(name, "h3", frame, wrap=True))
        texts.addWidget(text_label(sub, "dim", frame, wrap=True))
        row.addLayout(texts, 1)
        play = PlayButton(self.hub.bar, ("person", pid),
                          lambda: self.hub.play_person(pid, name), tr("试听这个声音"), frame)
        edit = icon_button("edit", tr("改名"), frame)
        edit.clicked.connect(lambda: self.hub.rename(pid))
        more = icon_button("more", tr("更多"), frame)
        more.clicked.connect(lambda: self.hub.more_menu(
            self, pid, self.session, more.mapToGlobal(QPoint(0, more.height()))))
        for button in (play, edit, more):
            row.addWidget(button)
        self.rows[pid] = frame
        return frame

    def _samples(self, pid: int) -> None:
        store = self.hub.store
        if store is None:
            return
        head = QLabel(tr("声纹样本"), self)
        head.setProperty("role", "kicker")
        head.setContentsMargins(0, 10, 0, 2)
        self.column.addWidget(head)
        prints = store.prints(pid)
        if not prints:
            empty = QLabel(tr("还没有样本"), self)
            empty.setProperty("role", "dim")
            self.column.addWidget(empty)
        name = self.hub.look(store.person(pid))[0]
        for item in reversed(prints):
            holder = QWidget(self)
            row = QHBoxLayout(holder)
            row.setContentsMargins(8, 0, 0, 0)
            row.setSpacing(4)
            kind = tr("手动添加") if item["source"] == "manual" else tr("自动")
            when = time.strftime("%m-%d %H:%M", time.localtime(item["created"]))
            label = text_label(f"{kind} · {when} · {item['seconds']:.1f} s", "dim", holder,
                               wrap=True)
            row.addWidget(label, 1)
            key = ("print", item["id"])
            play = PlayButton(
                self.hub.bar, key,
                partial(self.hub.play_file, item["audio"], name, key),
                tr("试听"), holder)
            play.setEnabled(bool(item["audio"]))
            drop = QPushButton(tr("移出"), holder)
            drop.setProperty("kind", "link")
            drop.clicked.connect(lambda _c=False, i=item["id"]: self.hub.delete_print(i))
            row.addWidget(play)
            row.addWidget(drop)
            self.column.addWidget(holder)
