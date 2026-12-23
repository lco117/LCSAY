"""声纹库：跨会话认得出的人，以及每个人手上的声纹样本。"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ..forms import with_help
from ..widgets.controls import keep_scrollbar
from .common import ScrollBody, icon_button
from .hub import Hub
from .insights import VoiceDialog
from .people import PeopleList


class VoicesView(QWidget):
    back = Signal()

    def __init__(self, hub: Hub, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub = hub
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        head = QHBoxLayout()
        back = icon_button("back", tr("返回会话列表"), self)
        back.clicked.connect(self.back)
        head.addWidget(back)
        title = QLabel(tr("声纹库"), self)
        title.setProperty("role", "h1")
        head.addWidget(title)
        head.addStretch(1)
        self.map_btn = QPushButton(tr("声纹图与样本…"), self)
        self.map_btn.setObjectName("VoiceInsight")
        self.map_btn.clicked.connect(lambda: VoiceDialog(hub, "", self.window()).exec())
        head.addWidget(self.map_btn)
        column.addLayout(head)
        hint = QLabel(tr("只收扬声器通道里别人的声音，全部存在本机。"), self)
        hint.setProperty("role", "hint")
        hint.setWordWrap(True)
        column.addWidget(with_help(hint, '只收扬声器通道里别人的声音，全部存在本机。起过名字、手动标记过、或说得够多的人会留在这里，以后的会话里也能认出来。每条样本都能试听和移出。', self))  # noqa: E501
        self.empty = QLabel(tr("声纹库还是空的"), self)
        self.empty.setProperty("role", "dim")
        column.addWidget(self.empty)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = ScrollBody(scroll)
        body = QVBoxLayout(inner)
        body.setContentsMargins(0, 0, 8, 0)
        self.people = PeopleList(hub, inner)
        body.addWidget(self.people)
        body.addStretch(1)
        scroll.setWidget(inner)
        keep_scrollbar(scroll)
        column.addWidget(scroll, 1)

    def refresh(self) -> None:
        store = self.hub.store
        library = [] if store is None else store.library()
        self.empty.setVisible(not library)
        self.map_btn.setVisible(bool(library))
        self.people.set_people(
            [(p, tr("{n} 句 · {k} 条样本", n=p["lines"], k=p["prints"])) for p in library])
