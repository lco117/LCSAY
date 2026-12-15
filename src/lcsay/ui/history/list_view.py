"""会话列表：两种样子。卡片按天分组，带按人分色的热闹程度；列表一场一行，带发言占比。"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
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
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ...history_store import DAY_S
from ...i18n import tr
from ...settings import LANG_LABELS
from .. import icons
from ..speaker_names import ME_COLOR, UNKNOWN_COLOR
from ..theme import current_tokens
from ..widgets.controls import Combo
from .common import (
    ActivityBars,
    AvatarStack,
    ClickFrame,
    ElidedLabel,
    ScrollBody,
    ShareBar,
    activity,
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
CARDS, ROWS = "cards", "rows"
FACE = 24
MAX_FACES = 4
FACE_STEP = 0.8              # 叠得浅一点，每个头像上的字都看得见
CLEAN_SOON_DAYS = 7          # 录音快到期了才提醒
#: 列表各列：(表头, 宽度；0 = 吃掉剩下的)
COLUMNS = (("", 28), ("编号", 38), ("名称", 0), ("发言占比", 150), ("时间", 88),
           ("时长", 78), ("句数", 44), ("人物", 84), ("", 28), ("", 28))
NAME_COL, SHARE_COL = 2, 3
#: 窄了先收这两列：(列号, 列表至少这么宽才显示)
OPTIONAL = ((5, 760), (7, 680))


@dataclass
class Speaker:
    key: tuple[str, int]
    name: str
    letter: str
    color: str
    lines: float
SINCE = (("全部时间", 0), ("今天", 1), ("最近 7 天", 7), ("最近 30 天", 30))


def since_ts(days: int, now: float | None = None) -> float:
    if not days:
        return 0.0
    now = time.time() if now is None else now
    local = time.localtime(now)
    midnight = now - (local.tm_hour * 3600 + local.tm_min * 60 + local.tm_sec)
    return midnight - (days - 1) * DAY_S


def group_by_room(sessions: list[dict]) -> list[dict]:
    """同一个房间（世界）的会话挨在一起；组按最近一场排，组内新的在前。

    每个会话多一个 `_group`：「房间名 · N 场」，没有房间名的归到「没认出房间」。
    """
    groups: dict[str, list[dict]] = {}
    for item in sessions:
        groups.setdefault(str(item.get("world") or "").strip(), []).append(item)
    ordered = sorted(groups.items(), key=lambda kv: -max(i["started"] for i in kv[1]))
    out: list[dict] = []
    for name, items in ordered:
        title = name or tr("没认出房间")
        label = tr("{room} · {n} 场", room=title, n=len(items))
        for item in sorted(items, key=lambda i: -i["started"]):
            out.append({**item, "_group": label})
    return out


class SessionList(QWidget):
    opened = Signal(str)
    voices_requested = Signal()
    settings_requested = Signal()
    import_requested = Signal()
    export_requested = Signal(list)      # 要导出的会话 id；空表 = 全部

    def __init__(self, hub: Hub, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub = hub
        self.limit = PAGE_SIZE
        self.cards: dict[str, ClickFrame] = {}
        self.picking = False                        # 多选模式：点一下是勾选，不是打开
        self.picked: set[str] = set()
        self.columns = 0
        self._days: list[tuple[QGridLayout, list[ClickFrame]]] = []
        self.rows: list[list[QWidget]] = []         # 列表样式的各行单元格（含表头）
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
        seg = QFrame(self)                          # 卡片 / 列表：两个图标合成一个分段控件
        seg.setProperty("role", "seg")
        seg_row = QHBoxLayout(seg)
        seg_row.setContentsMargins(0, 0, 0, 0)
        seg_row.setSpacing(0)
        self.views: dict[str, QToolButton] = {}
        for key, icon_name, text in ((CARDS, "grid", "卡片"), (ROWS, "rows", "列表")):
            view_btn = QToolButton(seg)
            view_btn.setProperty("seg", True)
            view_btn.setCheckable(True)
            view_btn.setAutoExclusive(True)
            view_btn.setFixedSize(30, 28)
            view_btn.setToolTip(tr(text))
            view_btn.setAccessibleName(tr(text))
            view_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            view_btn.setChecked(hub.ctx.settings.history_view == key)
            view_btn.setProperty("icon_name", icon_name)
            view_btn.clicked.connect(lambda _c=False, k=key: self.set_view(k))
            seg_row.addWidget(view_btn)
            self.views[key] = view_btn
        head.addWidget(seg)
        self._paint_views()
        head.addSpacing(8)
        voices = QPushButton(tr("声纹库"), self)
        voices.clicked.connect(self.voices_requested)
        head.addWidget(voices)
        setup = QPushButton(tr("记录设置"), self)
        setup.clicked.connect(self.settings_requested)
        head.addWidget(setup)
        self.more = icon_button("more", tr("更多"), self)     # 导入 / 导出 / 多选导出
        self.more.clicked.connect(self._tools_menu)
        head.addWidget(self.more)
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

        self.picks = QFrame(self)                   # 多选时的操作条
        bar = QHBoxLayout(self.picks)
        bar.setContentsMargins(0, 0, 0, 0)
        self.picked_label = QLabel("", self.picks)
        bar.addWidget(self.picked_label)
        bar.addStretch(1)
        every = QPushButton(tr("全选"), self.picks)
        every.clicked.connect(self._pick_all)
        self.export_picked = QPushButton(tr("导出所选…"), self.picks)
        self.export_picked.clicked.connect(
            lambda: self.export_requested.emit(sorted(self.picked)))
        done = QPushButton(tr("完成"), self.picks)
        done.clicked.connect(lambda: self.set_picking(False))
        for button in (every, self.export_picked, done):
            bar.addWidget(button)
        self.picks.setVisible(False)
        column.addWidget(self.picks)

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

    def set_view(self, view: str) -> None:
        """卡片 / 列表，记住选的哪个。"""
        for key, view_btn in self.views.items():
            view_btn.setChecked(key == view)
        self._paint_views()
        s = self.hub.ctx.settings
        if s.history_view != view:
            s.history_view = view
            self.hub.ctx.schedule_save()
            self.render_list()

    def _paint_views(self) -> None:
        """分段图标按选中与否上色（选中的用强调色）。"""
        tokens = current_tokens()
        for view_btn in self.views.values():
            color = tokens.accent if view_btn.isChecked() else tokens.dim
            view_btn.setIcon(icons.icon(str(view_btn.property("icon_name")), color, 16, 1.8))

    def _tools_menu(self) -> None:
        """「···」：导入、导出全部、多选导出（再点一次结束多选）。"""
        menu = QMenu(self)
        menu.addAction(tr("导入会话…")).triggered.connect(self.import_requested)
        menu.addAction(tr("导出全部会话…")).triggered.connect(
            lambda: self.export_requested.emit([]))
        menu.addSeparator()
        group = menu.addAction(tr("卡片按房间归类"))
        group.setCheckable(True)
        group.setChecked(self.hub.ctx.settings.history_group_rooms)
        group.triggered.connect(self._toggle_group)
        label = tr("结束选择") if self.picking else tr("选择多场导出")
        menu.addAction(label).triggered.connect(lambda: self.set_picking(not self.picking))
        # 菜单右缘对齐「···」按钮，免得伸出窗口右边
        left = self.more.width() - menu.sizeHint().width()
        menu.popup(self.more.mapToGlobal(QPoint(left, self.more.height())))

    def _toggle_group(self, on: bool) -> None:
        self.hub.ctx.settings.history_group_rooms = bool(on)
        self.hub.ctx.schedule_save()
        self.render_list()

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
        self.cards, self._days, self.rows = {}, [], []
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
        if s.history_view == ROWS:
            if sessions:
                self.list.addWidget(self._table(sessions[:self.limit]))
        else:
            self._grids(sessions[:self.limit])
        if len(sessions) > self.limit:
            more = QPushButton(tr("显示更早的会话"), self)
            more.clicked.connect(self._more)
            self.list.addWidget(more)
        self.list.addStretch(1)
        if self.picking:
            self.picked &= set(self.cards)          # 筛掉的会话不算选中
            self._picks_changed()
        self.columns = 0
        self._fit()

    def _more(self) -> None:
        self.limit += PAGE_SIZE
        self.render_list()

    def _grids(self, sessions: list[dict]) -> None:
        if self.hub.ctx.settings.history_group_rooms:
            sessions = group_by_room(sessions)
        day = ""
        for item in sessions:
            label = (item["_group"] if self.hub.ctx.settings.history_group_rooms
                     else day_label(item["started"]))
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

    def _fit(self) -> None:
        """按现在的宽度摆：卡片决定一行几张，列表决定收不收次要的列。"""
        self._place_cards()
        width = self.area.viewport().width()
        for cells in self.rows:
            for column, need in OPTIONAL:
                cells[column].setVisible(width >= need)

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
        self._fit()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self, self._fit)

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
            if left <= CLEAN_SOON_DAYS:
                tags.append(tr("录音 {n} 天后清理", n=max(0, left)))
        return tags

    def _speakers(self, item: dict) -> list[Speaker]:
        """本场说过话的人，句数多的在前；颜色和头像同聊天页一致。"""
        counts: dict[tuple[str, int], float] = {}
        for _ts, keys in item["voices"]:
            for key in keys:
                counts[key] = counts.get(key, 0.0) + 1.0 / len(keys)
        store = self.hub.store
        found = []
        for key, lines in sorted(counts.items(), key=lambda kv: -kv[1]):
            kind, pid = key
            if kind == "me":
                name, color, letter = tr("我"), ME_COLOR, tr("我")
            elif kind == "person":
                person = None if store is None else store.person(pid)
                name, color = self.hub.look(person)
                letter = self.hub.letter(person)
            else:
                name, color, letter = tr("未标记"), UNKNOWN_COLOR, "?"
            found.append(Speaker(key, name, letter, color, lines))
        return found

    def _faces(self, speakers: list[Speaker], parent: QWidget) -> QWidget:
        shown = speakers[:MAX_FACES]
        faces = AvatarStack([(x.letter, x.color) for x in shown] or [("?", UNKNOWN_COLOR)],
                            FACE, parent, ring=self.hub.ctx.tokens.surface, step=FACE_STEP,
                            tips=[self._said(x.name, x.lines) for x in shown])
        faces.setObjectName("Faces")
        return faces

    @staticmethod
    def _said(name: str, lines: float) -> str:
        """「Juke 63 句」；几个人合说的一句平分，所以可能有小数。"""
        return f"{name} {tr('{n} 句', n=f'{round(lines, 1):g}')}"

    def _slot_tips(self, voices: list, slots: list[dict],
                   order: dict[tuple[str, int], Speaker]) -> list[str]:
        """每根柱子的说明：哪段时间、共几句、各人几句。"""
        if not voices:
            return []
        first = voices[0][0]
        width = max(voices[-1][0] - first, 0.0) / len(slots)
        seconds = width < 60                        # 一段不到一分钟：时间写到秒
        out = []
        for index, slot in enumerate(slots):
            begin = clock(first + index * width, seconds)
            end = clock(first + (index + 1) * width, seconds)
            total = sum(slot.values())
            lines = [f"{begin} – {end} · " + (tr("{n} 句", n=f"{round(total, 1):g}")
                                             if total else tr("没人说话"))]
            lines += [self._said(order[key].name, slot[key]) for key in order if key in slot]
            out.append("\n".join(lines))
        return out

    @staticmethod
    def _share_tips(speakers: list[Speaker]) -> list[str]:
        total = sum(x.lines for x in speakers) or 1.0
        return [f"{SessionList._said(x.name, x.lines)} · {x.lines / total:.0%}" for x in speakers]

    @staticmethod
    def _details(item: dict) -> str:
        """卡片上放不下的：起止时间、语言、录音大小。"""
        text = [f"{clock(item['started'], False)} – {clock(item['ended'], False)}"]
        codes = " · ".join(tr(LANG_LABELS.get(c, c)) for c in guess_languages(item["sample"]))
        if codes:
            text.append(codes)
        if item["bytes"]:
            text.append(tr("录音 {size}", size=size_label(item["bytes"])))
        return "\n".join(text)

    def _name(self, item: dict) -> str:
        named = [x["name"] for x in item["shares"] if x["kind"] == "person" and x["name"]]
        return session_title(item, named, item["sample"])

    def _frame(self, sid: str, role: str) -> ClickFrame:
        frame = ClickFrame(role, self)
        frame.clicked.connect(lambda: self._clicked(sid))
        self.cards[sid] = frame
        self._mark(frame, sid)
        return frame

    def _clicked(self, sid: str) -> None:
        if not self.picking:
            self.opened.emit(sid)
            return
        self.picked.symmetric_difference_update({sid})
        frame = self.cards.get(sid)
        if frame is not None:
            self._mark(frame, sid)
        self._picks_changed()

    def _mark(self, frame: QFrame, sid: str) -> None:
        on = self.picking and sid in self.picked
        if bool(frame.property("picked")) != on:
            frame.setProperty("picked", on)
            frame.style().unpolish(frame)
            frame.style().polish(frame)

    def set_picking(self, on: bool) -> None:
        self.picking = on
        if not on:
            self.picked.clear()
        for sid, frame in self.cards.items():
            self._mark(frame, sid)
        self._picks_changed()

    def _pick_all(self) -> None:
        self.picked = set(self.cards)
        for sid, frame in self.cards.items():
            self._mark(frame, sid)
        self._picks_changed()

    def _picks_changed(self) -> None:
        self.picks.setVisible(self.picking)
        self.picked_label.setText(tr("已选 {n} 场", n=len(self.picked)))
        self.export_picked.setEnabled(bool(self.picked))

    def _star(self, item: dict, parent: QWidget) -> QWidget:
        star = star_button(bool(item["pinned"]), parent)
        star.clicked.connect(
            lambda _c=False: self.hub.set_favorite(item["id"], not item["pinned"]))
        return star

    def _more_button(self, item: dict, parent: QWidget) -> QWidget:
        more = icon_button("more", tr("更多"), parent)
        more.clicked.connect(
            lambda: self._menu(item, more.mapToGlobal(QPoint(0, more.height()))))
        return more

    def _play_button(self, item: dict, parent: QWidget) -> PlayButton:
        sid = item["id"]
        if not item["recorded"]:                # 照样能点：说一声为什么放不了
            return PlayButton(self.hub.bar, ("session", sid), self._no_audio,
                              tr("这场会话没有录音"), parent)
        return PlayButton(self.hub.bar, ("session", sid), lambda: self._play(sid),
                          tr("连续播放这场会话"), parent)

    def _chips(self, item: dict, row: QHBoxLayout, parent: QWidget) -> None:
        for tag in self._tags(item):
            chip = QLabel(f" {tag} ", parent)
            chip.setProperty("role", "chip")
            row.addWidget(chip)

    def _card(self, item: dict) -> ClickFrame:
        card = self._frame(item["id"], "session")
        card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        column = QVBoxLayout(card)
        column.setContentsMargins(12, 8, 8, 8)
        column.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(0)
        title = self._name(item)
        heading = ElidedLabel(title, "h3", card)
        heading.setObjectName("SessionTitle")
        heading.setToolTip(escape(title))
        top.addWidget(heading, 1)
        top.addWidget(self._star(item, card))
        top.addWidget(self._more_button(item, card))
        column.addLayout(top)

        meta = text_label(" · ".join([clock(item["started"], False),
                                      duration_label(item["ended"] - item["started"]),
                                      tr("{n} 句", n=item["lines"])]), "dim", card, wrap=True)
        meta.setToolTip(self._details(item))
        column.addWidget(meta)

        speakers = self._speakers(item)
        order = {x.key: x for x in speakers}
        slots = activity(item["voices"])
        bars = ActivityBars(
            [[(slot[key], order[key].color) for key in order if key in slot] for slot in slots],
            card, tips=self._slot_tips(item["voices"], slots, order))
        column.addWidget(bars)
        column.addStretch(1)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        bottom.addWidget(self._faces(speakers, card))
        self._chips(item, bottom, card)
        bottom.addStretch(1)
        bottom.addWidget(self._play_button(item, card))
        column.addLayout(bottom)
        return card

    # ---------- 列表样式 ----------
    def _table(self, sessions: list[dict]) -> QFrame:
        table = QFrame(self)
        table.setProperty("role", "table")
        column = QVBoxLayout(table)
        column.setContentsMargins(1, 1, 1, 1)
        column.setSpacing(0)
        head = QFrame(table)
        head.setProperty("role", "tablehead")
        names: list[QWidget] = []
        for text, _width in COLUMNS:
            label = QLabel(tr(text) if text else "", head)
            label.setProperty("role", "dim")
            names.append(label)
        self._line(head, names)
        column.addWidget(head)
        for item in sessions:
            column.addWidget(self._row(item))
        return table

    def _line(self, frame: QFrame, cells: list[QWidget]) -> None:
        """表头和每一行按同一套列宽摆。"""
        row = QHBoxLayout(frame)
        row.setContentsMargins(8, 4, 8, 4)
        row.setSpacing(10)
        for cell, (_text, width) in zip(cells, COLUMNS, strict=True):
            if width:
                cell.setFixedWidth(width)
                row.addWidget(cell, 0, Qt.AlignmentFlag.AlignVCenter)
            else:
                row.addWidget(cell, 1, Qt.AlignmentFlag.AlignVCenter)
        self.rows.append(cells)

    def _row(self, item: dict) -> ClickFrame:
        frame = self._frame(item["id"], "row")
        title = self._name(item)
        number, _sep, name = title.partition("  ")
        speakers = self._speakers(item)

        def dim(text: str) -> QLabel:
            label = QLabel(text, frame)
            label.setProperty("role", "dim")
            return label

        heading = QWidget(frame)
        inside = QHBoxLayout(heading)
        inside.setContentsMargins(0, 0, 0, 0)
        inside.setSpacing(6)
        label = ElidedLabel(name, "h3", heading)
        label.setObjectName("SessionTitle")
        label.setToolTip(escape(title))
        inside.addWidget(label, 1)
        self._chips(item, inside, heading)

        share = ShareBar([(x.lines, x.color) for x in speakers], frame,
                         tips=self._share_tips(speakers))
        when = dim(f"{day_label(item['started'])} {clock(item['started'], False)}")
        when.setToolTip(self._details(item))
        faces = QWidget(frame)
        holder = QHBoxLayout(faces)
        holder.setContentsMargins(0, 0, 0, 0)
        holder.addWidget(self._faces(speakers, faces))
        holder.addStretch(1)
        self._line(frame, [
            self._star(item, frame), dim(number), heading, share, when,
            dim(duration_label(item["ended"] - item["started"])), dim(str(item["lines"])),
            faces, self._play_button(item, frame), self._more_button(item, frame)])
        return frame

    def _no_audio(self) -> None:
        ctx = self.hub.ctx
        ctx.flash(tr("这场会话没有录音") if ctx.settings.history_audio
                  else tr("这场会话没有录音；想以后能回放，先打开「保存每句录音」"))

    def _play(self, sid: str) -> None:
        store = self.hub.store
        if store is None:
            return
        self.hub.bar.play([self.hub.line_clip(line, "")
                           for line in store.lines(sid) if line["audio"]], owner=("session", sid))

    def _menu(self, item: dict, at: QPoint) -> QMenu:
        sid = item["id"]
        menu = QMenu(self)
        menu.addAction(tr("改名")).triggered.connect(lambda: self.hub.rename_session(sid))
        label = tr("取消收藏") if item["pinned"] else tr("收藏（录音不会被自动清理）")
        menu.addAction(label).triggered.connect(
            lambda: self.hub.set_favorite(sid, not item["pinned"]))
        menu.addAction(tr("复制全文")).triggered.connect(
            lambda: self.hub.copy_transcript(sid))
        menu.addAction(tr("存成文本或字幕…")).triggered.connect(
            lambda: self.hub.save_transcript(sid, self))
        menu.addAction(tr("导出这场会话…")).triggered.connect(
            lambda: self.export_requested.emit([sid]))
        menu.addAction(tr("删除这场会话")).triggered.connect(
            lambda: self.hub.delete_session(sid))
        menu.popup(at)
        return menu
