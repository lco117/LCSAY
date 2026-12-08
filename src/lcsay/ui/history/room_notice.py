"""聊天里「进入某个世界」那一行：点一下展开当时房间里有谁。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ...i18n import tr
from .common import ClickFrame


def _line(parent: QWidget, text: str) -> QLabel:
    label = QLabel(parent)
    label.setTextFormat(Qt.TextFormat.PlainText)    # 里面是别人起的名字
    label.setText(text)
    label.setProperty("role", "dim")
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def roster_lines(people: dict) -> list[str]:
    """名单面板里的几段文字；没记下名单返回空列表。"""
    here, joined, left = people["here"], people["joined"], people["left"]
    seen = len(here) + len(joined)
    if not seen and not left:
        return []
    out = [tr("这次一共见到 {n} 人", n=max(seen, len(left)))]
    for template, names in (("进来时就在（{n}）：{names}", here),
                            ("后来加入（{n}）：{names}", joined),
                            ("中途离开（{n}）：{names}", left)):
        if names:
            out.append(tr(template, n=len(names), names="、".join(names)))
    return out


class RoomNotice(QWidget):
    toggled = Signal(bool)
    #: 面板里的「开始记名单」
    enable_requested = Signal()

    def __init__(self, text: str, people: dict, recording: bool, opened: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = text
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        head = ClickFrame("roomHead", self)
        head.setToolTip(tr("点开看房间里的人"))
        row = QHBoxLayout(head)
        row.setContentsMargins(0, 2, 0, 2)
        self.title = _line(head, "")
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(self.title)
        head.clicked.connect(self.toggle)
        column.addWidget(head)

        self.body = QWidget(self)
        body = QVBoxLayout(self.body)
        body.setContentsMargins(24, 0, 24, 4)
        body.setSpacing(2)
        lines = roster_lines(people)
        if not lines:
            lines = [tr("这次没记到别人") if recording else tr("没记下名单")]
        for item in lines:
            body.addWidget(_line(self.body, item))
        if not recording:
            enable = QPushButton(tr("开始记名单（只存在本机，导出时不带）"), self.body)
            enable.setProperty("kind", "link")
            enable.clicked.connect(self.enable_requested)
            body.addWidget(enable, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addWidget(self.body)
        self._set_open(opened)

    def text(self) -> str:
        return self._text

    def is_open(self) -> bool:
        return not self.body.isHidden()

    def toggle(self) -> None:
        self._set_open(not self.is_open())
        self.toggled.emit(self.is_open())

    def _set_open(self, on: bool) -> None:
        self.body.setVisible(on)
        self.title.setText(f"{self._text}  {'▾' if on else '▸'}")
