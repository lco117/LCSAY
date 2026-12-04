"""会话列表：按天分组的卡片，带时长、语言、各人发言占比、开头几句和录音情况。"""

from __future__ import annotations

import math
import time
from html import escape

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...history_store import DAY_S
from ...i18n import tr
from ...settings import LANG_LABELS
from ..speaker_names import ME_COLOR, UNKNOWN_COLOR
from ..widgets.controls import Combo
from .common import (
    ClickFrame,
    ScrollBody,
    ShareBar,
    clear_layout,
    clock,
    day_label,
    duration_label,
    guess_languages,
    icon_button,
    size_label,
    text_label,
)
from .hub import Hub
from .player import PlayButton

PAGE_SIZE = 40
SINCE = (("全部时间", 0), ("今天", 1), ("最近 7 天", 7), ("最近 30 天", 30))


def since_ts(days: int, now: float | None = None) -> float:
    if not days:
        return 0.0
    now = time.time() if now is None else now
    local = time.localtime(now)
    midnight = now - (local.tm_hour * 3600 + local.tm_min * 60 + local.tm_sec)
    return midnight - (days - 1) * DAY_S


class SessionList(QWidget):
    opened = Signal(str)
    voices_requested = Signal()
    settings_requested = Signal()

    def __init__(self, hub: Hub, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub = hub
        self.limit = PAGE_SIZE
        self.cards: dict[str, ClickFrame] = {}
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel(tr("会话历史"), self)
        title.setProperty("role", "h1")
        head.addWidget(title)
        self.usage = QLabel("", self)
        self.usage.setProperty("role", "dim")
        head.addWidget(self.usage)
        head.addStretch(1)
        voices = QPushButton(tr("声纹库"), self)
        voices.clicked.connect(self.voices_requested)
        head.addWidget(voices)
        setup = QPushButton(tr("记录设置"), self)
        setup.clicked.connect(self.settings_requested)
        head.addWidget(setup)
        column.addLayout(head)

        filters = QHBoxLayout()
        self.person = Combo(self)
        self.person.setMinimumWidth(150)
        self.since = Combo(self)
        for label, days in SINCE:
            self.since.addItem(tr(label), days)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText(tr("搜索原文和译文"))
        self.search.setClearButtonEnabled(True)
        filters.addWidget(self.person)
        filters.addWidget(self.since)
        filters.addWidget(self.search, 1)
        column.addLayout(filters)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = ScrollBody(scroll)
        self.list = QVBoxLayout(inner)
        self.list.setContentsMargins(0, 0, 4, 0)
        self.list.setSpacing(10)
        scroll.setWidget(inner)
        column.addWidget(scroll, 1)

        self._typing = QTimer(self)
        self._typing.setSingleShot(True)
        self._typing.setInterval(300)
        self._typing.timeout.connect(self.render_list)
        self.search.textChanged.connect(lambda _t: self._typing.start())
        self.person.currentIndexChanged.connect(lambda _i: self.render_list())
        self.since.currentIndexChanged.connect(lambda _i: self.render_list())

    def _fill_people(self) -> None:
        store = self.hub.store
        chosen = self.person.currentData()
        self.person.blockSignals(True)
        self.person.clear()
        self.person.addItem(tr("全部人物"), 0)
        for person in (store.people() if store is not None else []):
            if person["number"]:
                self.person.addItem(self.hub.look(person)[0], person["id"])
        self.person.setCurrentIndex(max(0, self.person.findData(chosen)))
        self.person.blockSignals(False)

    def refresh(self) -> None:
        self._fill_people()
        self.render_list()

    def render_list(self) -> None:
        clear_layout(self.list)
        self.cards = {}
        store = self.hub.store
        sessions = [] if store is None else store.sessions(
            person=self.person.currentData() or None,
            since=since_ts(int(self.since.currentData() or 0)),
            search=self.search.text())
        s = self.hub.ctx.settings
        used = 0 if store is None else store.audio_bytes()
        self.usage.setText(tr("{n} 场 · 录音 {used} / {cap}", n=len(sessions),
                              used=size_label(used), cap=f"{s.history_max_gb:g} GB"))
        if not sessions:
            empty = QLabel(tr("还没有会话。开始说话或听扬声器通道，识别出的每一句都会记在这里。")
                           if s.history_enabled else tr("会话记录关着，到「记录设置」里打开。"), self)  # noqa: E501
            empty.setProperty("role", "hint")
            empty.setWordWrap(True)
            self.list.addWidget(empty)
        day = ""
        for item in sessions[:self.limit]:
            label = day_label(item["started"])
            if label != day:
                day = label
                head = QLabel(day, self)
                head.setProperty("role", "kicker")
                self.list.addWidget(head)
            self.list.addWidget(self._card(item))
        if len(sessions) > self.limit:
            more = QPushButton(tr("显示更早的会话"), self)
            more.clicked.connect(self._more)
            self.list.addWidget(more)
        self.list.addStretch(1)

    def _more(self) -> None:
        self.limit += PAGE_SIZE
        self.render_list()

    def _tags(self, item: dict) -> list[str]:
        s = self.hub.ctx.settings
        journal = self.hub.journal
        tags = []
        if journal is not None and journal.session == item["id"]:
            tags.append(tr("进行中"))
        unnamed = sum(1 for x in item["shares"] if x["kind"] == "person" and not x["name"])
        if unnamed:
            tags.append(tr("{n} 个待命名", n=unnamed))
        if item["pinned"]:
            tags.append(tr("★ 永久保留"))
        elif item["recorded"] and s.history_keep_days > 0:
            left = math.ceil((item["ended"] + s.history_keep_days * DAY_S - time.time()) / DAY_S)
            tags.append(tr("录音 {n} 天后清理", n=max(0, left)))
        return tags

    def _card(self, item: dict) -> ClickFrame:
        sid = item["id"]
        card = ClickFrame("session", self)
        card.clicked.connect(lambda: self.opened.emit(sid))
        column = QVBoxLayout(card)
        column.setContentsMargins(14, 10, 10, 12)
        column.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(10)
        when = QLabel(f"{clock(item['started'], False)} – {clock(item['ended'], False)}", card)
        when.setProperty("role", "h2")
        top.addWidget(when)
        codes = " · ".join(tr(LANG_LABELS.get(c, c)) for c in guess_languages(item["sample"]))
        meta = [duration_label(item["ended"] - item["started"]), tr("{n} 句", n=item["lines"])]
        if codes:
            meta.append(codes)
        if item["bytes"]:
            meta.append(tr("录音 {size}", size=size_label(item["bytes"])))
        info = text_label(" · ".join(meta), "dim", card, wrap=True)
        top.addWidget(info, 1)
        play = PlayButton(self.hub.bar, ("session", sid), lambda: self._play(sid),
                          tr("连续播放这场会话"), card)
        play.setEnabled(bool(item["recorded"]))
        top.addWidget(play)
        more = icon_button("more", tr("更多"), card)
        more.clicked.connect(
            lambda: self._menu(item, more.mapToGlobal(QPoint(0, more.height()))))
        top.addWidget(more)
        column.addLayout(top)
        tags = self._tags(item)
        if tags:
            row = QHBoxLayout()
            row.setSpacing(6)
            for tag in tags:
                chip = QLabel(f" {tag} ", card)
                chip.setProperty("role", "chip")
                row.addWidget(chip)
            row.addStretch(1)
            column.addLayout(row)

        looks = []
        for share in item["shares"]:
            if share["kind"] == "me":
                looks.append((tr("我"), ME_COLOR, share))
            elif share["kind"] == "person":
                name, color = self.hub.look(share)
                looks.append((name, color, share))
            else:
                looks.append((tr("未标记"), UNKNOWN_COLOR, share))
        column.addWidget(ShareBar([(x["seconds"] or x["lines"], c) for _n, c, x in looks], card))
        # 图例要能换行，用一条富文本；人名是用户填的，得转义
        entries = []
        for name, color, share in looks[:8]:
            text = escape(f"{name} {tr('{n} 句', n=share['lines'])}").replace(" ", "&nbsp;")
            entries.append(f'<span style="color:{color}">●</span>&nbsp;{text}')
        legend = QLabel("&nbsp;&nbsp;&nbsp; ".join(entries), card)
        legend.setTextFormat(Qt.TextFormat.RichText)
        legend.setProperty("role", "dim")
        legend.setWordWrap(True)
        column.addWidget(legend)
        for line in item["preview"]:
            preview = text_label(line["src"].replace("\n", " "), "hint", card, wrap=True)
            preview.setWordWrap(False)
            column.addWidget(preview)
        self.cards[sid] = card
        return card

    def _play(self, sid: str) -> None:
        store = self.hub.store
        if store is None:
            return
        self.hub.bar.play([self.hub.line_clip(line, clock(line["ts"]))
                           for line in store.lines(sid) if line["audio"]], owner=("session", sid))

    def _menu(self, item: dict, at: QPoint) -> QMenu:
        menu = QMenu(self)
        label = tr("取消永久保留") if item["pinned"] else tr("永久保留录音")
        menu.addAction(label).triggered.connect(
            lambda: self._pin(item["id"], not item["pinned"]))
        menu.addAction(tr("删除这场会话")).triggered.connect(
            lambda: self.hub.delete_session(item["id"]))
        menu.popup(at)
        return menu

    def _pin(self, sid: str, on: bool) -> None:
        if self.hub.store is not None:
            self.hub.store.set_pinned(sid, on)
            self.render_list()
