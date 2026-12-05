"""会话列表：按天分组的卡片，带时长、语言、各人发言占比、开头几句和录音情况。"""

from __future__ import annotations

import math
import time
from html import escape

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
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
    ElidedLabel,
    ScrollBody,
    ShareBar,
    clear_layout,
    clock,
    day_label,
    duration_label,
    guess_languages,
    icon_button,
    session_title,
    size_label,
    star_button,
    text_label,
)
from .hub import Hub
from .player import PlayButton

PAGE_SIZE = 40
CARD_MIN_W = 270             # 卡片最窄这么宽，放得下几张就排几列
CARD_GAP = 10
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
        self.columns = 0
        self._days: list[tuple[QGridLayout, list[ClickFrame]]] = []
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
        self.favorite = QPushButton(tr("只看收藏"), self)
        self.favorite.setProperty("kind", "chip")
        self.favorite.setCheckable(True)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText(tr("搜索会话名、#编号、人名、原文和译文"))
        self.search.setClearButtonEnabled(True)
        filters.addWidget(self.person)
        filters.addWidget(self.since)
        filters.addWidget(self.favorite)
        filters.addWidget(self.search, 1)
        column.addLayout(filters)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area = scroll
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
        self.favorite.toggled.connect(lambda _on: self.render_list())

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
        self.cards, self._days = {}, []
        store = self.hub.store
        sessions = [] if store is None else store.sessions(
            person=self.person.currentData() or None,
            since=since_ts(int(self.since.currentData() or 0)),
            search=self.search.text(), favorite=self.favorite.isChecked())
        s = self.hub.ctx.settings
        used = 0 if store is None else store.audio_bytes()
        self.usage.setText(tr("{n} 场 · 录音 {used} / {cap}", n=len(sessions),
                              used=size_label(used), cap=f"{s.history_max_gb:g} GB"))
        if not sessions:
            filtered = bool(self.search.text().strip() or self.favorite.isChecked()
                            or self.person.currentData() or self.since.currentData())
            empty = QLabel(tr("没有符合条件的会话") if filtered
                           else tr("还没有会话。开始说话或听扬声器通道，识别出的每一句都会记在这里。")  # noqa: E501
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
                grid = QGridLayout()
                grid.setSpacing(CARD_GAP)
                self.list.addLayout(grid)
                self._days.append((grid, []))
            self._days[-1][1].append(self._card(item))
        self.columns = 0
        self._place_cards()
        if len(sessions) > self.limit:
            more = QPushButton(tr("显示更早的会话"), self)
            more.clicked.connect(self._more)
            self.list.addWidget(more)
        self.list.addStretch(1)

    def _more(self) -> None:
        self.limit += PAGE_SIZE
        self.render_list()

    def _place_cards(self) -> None:
        """按现在的宽度决定一行排几张，列数变了才重摆。"""
        width = self.area.viewport().width() - 4
        columns = max(1, (width + CARD_GAP) // (CARD_MIN_W + CARD_GAP))
        if columns == self.columns:
            return
        for grid, cards in self._days:
            while grid.count():
                item = grid.takeAt(0)
                old = None if item is None else item.widget()
                if old is not None and old.objectName() == "Blank":
                    old.deleteLater()
            for index in range(max(columns, self.columns)):
                grid.setColumnStretch(index, 1 if index < columns else 0)
            for index, card in enumerate(cards):
                grid.addWidget(card, index // columns, index % columns)
            # 不满一行时拿空位补齐，各天的卡片才一样宽
            for index in range(len(cards), columns):
                blank = QWidget(grid.parentWidget())
                blank.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
                blank.setObjectName("Blank")
                grid.addWidget(blank, 0, index)
        self.columns = columns

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._place_cards()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self, self._place_cards)

    def _tags(self, item: dict) -> list[str]:
        s = self.hub.ctx.settings
        journal = self.hub.journal
        tags = []
        if journal is not None and journal.session == item["id"]:
            tags.append(tr("进行中"))
        unnamed = sum(1 for x in item["shares"] if x["kind"] == "person" and not x["name"])
        if unnamed:
            tags.append(tr("{n} 个待命名", n=unnamed))
        if not item["pinned"] and item["recorded"] and s.history_keep_days > 0:
            left = math.ceil((item["ended"] + s.history_keep_days * DAY_S - time.time()) / DAY_S)
            tags.append(tr("录音 {n} 天后清理", n=max(0, left)))
        return tags

    def _card(self, item: dict) -> ClickFrame:
        sid = item["id"]
        card = ClickFrame("session", self)
        card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        card.clicked.connect(lambda: self.opened.emit(sid))
        column = QVBoxLayout(card)
        column.setContentsMargins(12, 8, 8, 10)
        column.setSpacing(4)

        looks = []
        for share in item["shares"]:
            if share["kind"] == "me":
                looks.append((tr("我"), ME_COLOR, share))
            elif share["kind"] == "person":
                name, color = self.hub.look(share)
                looks.append((name, color, share))
            else:
                looks.append((tr("未标记"), UNKNOWN_COLOR, share))
        named = [x["name"] for x in item["shares"] if x["kind"] == "person" and x["name"]]

        top = QHBoxLayout()
        top.setSpacing(0)
        title = session_title(item, named, item["sample"])
        heading = ElidedLabel(title, "h3", card)
        heading.setObjectName("SessionTitle")
        heading.setToolTip(escape(title))
        top.addWidget(heading, 1)
        star = star_button(bool(item["pinned"]), card)
        star.clicked.connect(lambda _c=False: self.hub.set_favorite(sid, not item["pinned"]))
        top.addWidget(star)
        more = icon_button("more", tr("更多"), card)
        more.clicked.connect(
            lambda: self._menu(item, more.mapToGlobal(QPoint(0, more.height()))))
        top.addWidget(more)
        column.addLayout(top)

        codes = " · ".join(tr(LANG_LABELS.get(c, c)) for c in guess_languages(item["sample"]))
        meta = [f"{clock(item['started'], False)} – {clock(item['ended'], False)}",
                duration_label(item["ended"] - item["started"]), tr("{n} 句", n=item["lines"])]
        if codes:
            meta.append(codes)
        if item["bytes"]:
            meta.append(tr("录音 {size}", size=size_label(item["bytes"])))
        column.addWidget(text_label(" · ".join(meta), "dim", card, wrap=True))

        column.addWidget(ShareBar([(x["seconds"] or x["lines"], c) for _n, c, x in looks], card))
        # 图例要能换行，用一条富文本；人名是用户填的，得转义
        entries = []
        for name, color, share in looks[:4]:
            text = escape(f"{name} {tr('{n} 句', n=share['lines'])}").replace(" ", "&nbsp;")
            entries.append(f'<span style="color:{color}">●</span>&nbsp;{text}')
        if len(looks) > 4:
            entries.append(f"+{len(looks) - 4}")
        legend = text_label("", "dim", card, wrap=True)
        legend.setTextFormat(Qt.TextFormat.RichText)
        legend.setText("&nbsp;&nbsp; ".join(entries))
        column.addWidget(legend)
        spoken = [x["src"].replace("\n", " ") for x in item["preview"]]
        for text in [x for x in spoken if x not in title][:1]:      # 别和名字重复
            column.addWidget(ElidedLabel(text, "hint", card))
        column.addStretch(1)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        for tag in self._tags(item):
            chip = QLabel(f" {tag} ", card)
            chip.setProperty("role", "chip")
            bottom.addWidget(chip)
        bottom.addStretch(1)
        play = PlayButton(self.hub.bar, ("session", sid), lambda: self._play(sid),
                          tr("连续播放这场会话"), card)
        play.setEnabled(bool(item["recorded"]))
        bottom.addWidget(play)
        column.addLayout(bottom)
        self.cards[sid] = card
        return card

    def _play(self, sid: str) -> None:
        store = self.hub.store
        if store is None:
            return
        self.hub.bar.play([self.hub.line_clip(line, clock(line["ts"]))
                           for line in store.lines(sid) if line["audio"]], owner=("session", sid))

    def _menu(self, item: dict, at: QPoint) -> QMenu:
        sid = item["id"]
        menu = QMenu(self)
        menu.addAction(tr("改名")).triggered.connect(lambda: self.hub.rename_session(sid))
        label = tr("取消收藏") if item["pinned"] else tr("收藏（录音不会被自动清理）")
        menu.addAction(label).triggered.connect(
            lambda: self.hub.set_favorite(sid, not item["pinned"]))
        menu.addAction(tr("删除这场会话")).triggered.connect(
            lambda: self.hub.delete_session(sid))
        menu.popup(at)
        return menu
