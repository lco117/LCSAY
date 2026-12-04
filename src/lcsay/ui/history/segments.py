"""多人句的手动标记：波形上按换人位置分段，点选、拖两端调整、指给某人。"""

from __future__ import annotations

from functools import partial

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...history_store import RATE
from ...i18n import tr
from ...speakers import NEW_PERSON
from .. import icons
from ..theme import current_tokens
from ..widgets.controls import Combo
from .common import text_label
from .hub import Hub
from .player import PlayButton

GRAB_PX = 7
MIN_SPAN = RATE * 3 // 10        # 拖动时一段至少留 0.3 秒
_SKIP, _CLEAR = -2, -3           # 下拉框里的「请选择」与「不标」


def part_numbers(parts: list[dict]) -> dict[int, int]:
    """段下标 → 序号 1、2、3…（没人认领的重叠段不编号）。"""
    listed = [i for i, p in enumerate(parts) if p["kind"] == "voice" or p.get("person")]
    return {index: number for number, index in enumerate(listed, 1)}


class SegmentStrip(QWidget):
    picked = Signal(int)                 # 点中了第几段
    resized = Signal(int, int)           # 选中段拖出来的新范围（采样点）

    def __init__(self, audio: np.ndarray, parts: list[dict], looks: list[tuple[str, str]],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.audio, self.parts, self.looks = audio, parts, looks
        self.selected = -1
        self.span = (0, 0)
        self._drag = ""
        self.setFixedHeight(64)
        self.setMouseTracking(True)

    def select(self, index: int, span: tuple[int, int] | None = None) -> None:
        self.selected = index if 0 <= index < len(self.parts) else -1
        if self.selected >= 0:
            part = self.parts[self.selected]
            self.span = span or (part["s"], part["e"])
        self.update()

    # ---------- 坐标 ----------
    def _x(self, sample: float) -> float:
        return sample / max(1, len(self.audio)) * self.width()

    def _sample(self, x: float) -> int:
        return int(max(0.0, min(1.0, x / max(1, self.width()))) * len(self.audio))

    def _range(self, index: int) -> tuple[int, int]:
        if index == self.selected:
            return self.span
        return self.parts[index]["s"], self.parts[index]["e"]

    # ---------- 绘制 ----------
    def paintEvent(self, _event) -> None:
        tokens = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(tokens.alt))
        painter.drawRoundedRect(QRectF(self.rect()), 6, 6)
        for index, part in enumerate(self.parts):
            start, stop = self._range(index)
            area = QRectF(self._x(start), 2, max(2.0, self._x(stop) - self._x(start)),
                          self.height() - 4)
            name, color = self.looks[index]
            fill = QColor(color)
            fill.setAlpha(90 if name else 40)
            if part["kind"] == "overlap" and not name:
                painter.setBrush(QBrush(QColor(tokens.dim), Qt.BrushStyle.BDiagPattern))
            else:
                painter.setBrush(fill)
            painter.setPen(QPen(QColor(tokens.text), 1.5) if index == self.selected
                           else Qt.PenStyle.NoPen)
            painter.drawRoundedRect(area, 4, 4)
            number = part_numbers(self.parts).get(index)
            caption = f"{number}  {name}".strip() if number else name or tr("重叠")
            painter.setPen(QColor(tokens.text))
            painter.drawText(area.adjusted(5, 2, -3, 0), Qt.AlignmentFlag.AlignTop,
                             painter.fontMetrics().elidedText(
                                 caption, Qt.TextElideMode.ElideRight, int(area.width()) - 8))
            if index == self.selected:
                painter.setPen(QPen(QColor(tokens.accent), 3))
                for x in (area.left() + 1, area.right() - 1):
                    painter.drawLine(QPointF(x, 12), QPointF(x, self.height() - 12))
        self._wave(painter, QColor(tokens.dim))
        painter.end()

    def _wave(self, painter: QPainter, color: QColor) -> None:
        columns = max(1, self.width() // 3)
        if len(self.audio) < columns:
            return
        step = len(self.audio) // columns
        peaks = np.abs(self.audio[:step * columns]).reshape(columns, step).max(axis=1)
        peaks = peaks / max(1e-3, float(peaks.max()))
        painter.setPen(QPen(color, 1.5))
        middle = self.height() * 0.62
        for i, peak in enumerate(peaks):
            half = 1 + float(peak) * self.height() * 0.28
            painter.drawLine(QPointF(i * 3 + 1.5, middle - half),
                             QPointF(i * 3 + 1.5, middle + half))

    # ---------- 鼠标 ----------
    def _edge(self, x: float) -> str:
        if self.selected < 0:
            return ""
        if abs(x - self._x(self.span[0])) <= GRAB_PX:
            return "start"
        if abs(x - self._x(self.span[1])) <= GRAB_PX:
            return "stop"
        return ""

    def mousePressEvent(self, event: QMouseEvent) -> None:
        x = event.position().x()
        self._drag = self._edge(x)
        if self._drag:
            return
        sample = self._sample(x)
        hits = [i for i in range(len(self.parts))
                if self._range(i)[0] <= sample <= self._range(i)[1]]
        if hits:                              # 叠着的几段取最短的那段
            self.picked.emit(min(hits, key=lambda i: self._range(i)[1] - self._range(i)[0]))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        x = event.position().x()
        if not self._drag:
            self.setCursor(Qt.CursorShape.SizeHorCursor if self._edge(x)
                           else Qt.CursorShape.PointingHandCursor)
            return
        start, stop = self.span
        if self._drag == "start":
            start = min(self._sample(x), stop - MIN_SPAN)
        else:
            stop = max(self._sample(x), start + MIN_SPAN)
        self.span = (max(0, start), min(len(self.audio), stop))
        self.update()

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        if self._drag:
            self._drag = ""
            self.resized.emit(*self.span)


class SegmentEditor(QWidget):
    """`state`：选中段与拖动结果，由聊天视图保管，重画后还在。"""

    def __init__(self, hub: Hub, session: str, line: dict, audio: np.ndarray,
                 state: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub, self.line, self.state = hub, line, state
        parts = line["parts"]
        store = hub.store
        looks = [hub.look(store.person(p["person"]) if store and p.get("person") else None)
                 for p in parts]
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 4, 0, 0)
        column.setSpacing(6)
        self.strip = SegmentStrip(audio, parts, looks, self)
        self.strip.picked.connect(self._pick)
        self.strip.resized.connect(self._resized)
        column.addWidget(self.strip)
        hint = QLabel(tr("点色块试听，拖两端调整范围。斜纹是两人叠着的部分，只能标名字，不会加进声纹。"), self)  # noqa: E501
        hint.setProperty("role", "hint")
        hint.setWordWrap(True)
        column.addWidget(hint)
        numbers = part_numbers(parts)
        for index, part in enumerate(parts):
            if index not in numbers:
                continue
            name, color = looks[index]
            row = QHBoxLayout()
            row.setSpacing(8)
            who = QLabel(f"{numbers[index]}  {name}".strip(), self)
            who.setFixedWidth(80)
            who.setStyleSheet(f"color: {color}; background: transparent;")
            row.addWidget(who)
            seconds = (part["e"] - part["s"]) / RATE
            button = QPushButton(f"{seconds:.1f} s", self)
            button.setProperty("kind", "chip")
            button.clicked.connect(lambda _c=False, i=index: self._pick(i))
            row.addWidget(PlayButton(hub.bar, ("seg", line["id"], part["s"], part["e"]),
                                     partial(self._pick, index), tr("试听"), self))
            row.addWidget(button)
            row.addWidget(text_label(part.get("text", ""), "", self, wrap=True), 1)
            column.addLayout(row)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.listen = QPushButton(tr("试听选中"), self)
        self.listen.clicked.connect(self._play)
        hub.bar.state_changed.connect(self._sync_listen)
        bar.addWidget(self.listen)
        bar.addWidget(QLabel(tr("这段是"), self))
        self.who = Combo(self)
        self.who.addItem(tr("请选择"), _SKIP)
        for person in hub.shown_people(session):
            self.who.addItem(hub.look(person)[0], person["id"])
        self.who.addItem(tr("新建一个人"), NEW_PERSON)
        self.who.addItem(tr("不标"), _CLEAR)
        bar.addWidget(self.who)
        bar.addStretch(1)
        column.addLayout(bar)
        confirm = QHBoxLayout()                 # 分两行：窗口收到最窄时一行摆不下
        confirm.setSpacing(8)
        self.enrich = QCheckBox(tr("同时用来充实声纹"), self)
        self.enrich.setChecked(hub.enrich)
        self.enrich.toggled.connect(hub._set_enrich)
        confirm.addWidget(self.enrich)
        self.apply = QPushButton(tr("确定"), self)
        self.apply.setProperty("kind", "primary")
        self.apply.clicked.connect(self._apply)
        confirm.addWidget(self.apply)
        confirm.addStretch(1)
        column.addLayout(confirm)
        self._show(state.get("selected", -1), state.get("span"))

    def _show(self, index: int, span: tuple[int, int] | None = None) -> None:
        self.strip.select(index, span)
        has = self.strip.selected >= 0
        for widget in (self.listen, self.who, self.apply):
            widget.setEnabled(has)
        if has:
            person = self.line["parts"][self.strip.selected].get("person")
            self.who.setCurrentIndex(max(0, self.who.findData(person if person else _SKIP)))
        self._sync_listen()

    def _pick(self, index: int) -> None:
        self.state.update(selected=index, span=None)
        self._show(index)
        self._play()

    def _selected_key(self) -> object:
        if self.strip.selected < 0:
            return None
        return ("seg", self.line["id"], *self.strip.span)

    def _sync_listen(self) -> None:
        playing = self.hub.bar.is_current(self._selected_key()) and not self.hub.bar.paused
        self.listen.setText(tr("暂停") if playing else tr("试听选中"))
        self.listen.setIcon(icons.icon("pause" if playing else "play", current_tokens().dim, 14))

    def _resized(self, start: int, stop: int) -> None:
        self.state["span"] = (start, stop)
        self._sync_listen()

    def _play(self) -> None:
        if self.strip.selected >= 0:
            start, stop = self.strip.span
            self.hub.bar.press(self._selected_key(), lambda: self.hub.play_range(
                self.line["id"], start, stop, tr("选中的一段")))

    def _apply(self) -> None:
        index, choice = self.strip.selected, self.who.currentData()
        if index < 0 or choice == _SKIP:
            return
        span = self.strip.span
        self.state["span"] = None
        self.hub.assign(self.line["id"], None if choice == _CLEAR else choice, index, span)
