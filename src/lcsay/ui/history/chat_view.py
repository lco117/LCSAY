"""一场会话的聊天视图：每句一个气泡，旁边的耳朵回放；点头像指认是谁；右侧是人物与录音面板。"""

from __future__ import annotations

import json
import threading
import time
from html import escape

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ... import history_analysis
from ...history_store import rosters
from ...hotword_marks import ECHO, SPOKEN, hotwords_in, remedy, set_mark, undo_remedy
from ...i18n import tr
from ...outputs import set_clipboard
from ...settings import split_hotwords
from ...vrchat_photos import Photo
from .. import icons, phrase_menu
from ..dialogs.ask_card import add_line_actions
from ..theme import current_tokens
from ..widgets.controls import keep_scrollbar
from .common import (
    Avatar,
    AvatarStack,
    ElidedLabel,
    ScrollBody,
    clear_layout,
    clock,
    day_label,
    icon_button,
    is_unmarked,
    line_people,
    mark_found,
    presence_text,
    restyle,
    segment_label,
    session_title,
    size_label,
    star_button,
    text_label,
)
from .hub import Hub
from .insights import TalkDialog, VoiceDialog
from .people import PeopleList
from .photos import Album, PhotoRow
from .pick import PickBar, sync_covers
from .player import PlayButton
from .room_notice import RoomNotice
from .segments import SegmentList
from .talk_image import MOST, show_talk_image

PAGE_SIZE = 40           # 先画这么多句；滚到顶再往前加这么多。每句十来个控件，多了打开就卡
FIRST_SIZE = 14          # 刚点进来先画最后这几句，马上能看；一瞬间后补齐到 PAGE_SIZE
FILL_MS = 30
LOAD_AT_PX = 80          # 离顶这么近就开始加载
PANEL_W = 300
BUBBLE_PAD = 12
SLIDE_MS = 180
GROUP_S = 120            # 这么近的几条进出、几张照片合成一行
PHOTOS_S = 900           # 只看照片时，隔这么久以内的放一起
ALL, UNKNOWN, ME = "all", "unknown", "me"
STARRED, NOTED, SHAKY_ONLY = "starred", "noted", "shaky"
PHOTOS = "photos"


def _hug(frame: QFrame, labels: list[QLabel]) -> None:
    """气泡最宽只到最长那一行字；更长的照常按可用宽度换行。"""
    widest = 0
    for label in labels:
        label.ensurePolished()
        metrics = label.fontMetrics()
        text = str(label.property("plain") or label.text())     # 标了底色的是富文本，量原来的字
        widest = max([widest, *(metrics.horizontalAdvance(x) for x in text.split("\n"))])
    frame.setMaximumWidth(widest + 2 * BUBBLE_PAD + 8)


class SidePanel(QScrollArea):
    def __init__(self, hub: Hub, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub = hub
        self.sid = ""
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedWidth(PANEL_W)
        self.setObjectName("SidePanel")             # 底色和聊天区分开
        inner = ScrollBody(self)
        inner.setObjectName("SidePanelBody")
        column = QVBoxLayout(inner)
        column.setContentsMargins(10, 10, 8, 10)
        column.setSpacing(6)
        head = self.head = QLabel(tr("本场人物"), inner)
        head.setProperty("role", "h3")
        column.addWidget(head)
        self.people = PeopleList(hub, inner)
        column.addWidget(self.people)
        self.unknown = QLabel("", inner)
        self.unknown.setProperty("role", "dim")
        self.unknown.setWordWrap(True)
        column.addWidget(self.unknown)
        self.again = QPushButton(tr("重新识别这场会话…"), inner)
        self.again.setObjectName("Reidentify")
        self.again.clicked.connect(lambda _c=False: hub.ask_reidentify(self.sid))
        column.addWidget(self.again)
        self.talk = QPushButton(tr("说话占比与时间线…"), inner)
        self.talk.setObjectName("TalkInsight")
        column.addWidget(self.talk)
        self.voices = QPushButton(tr("声纹图与样本…"), inner)
        self.voices.setObjectName("VoiceInsight")
        column.addWidget(self.voices)
        record = QLabel(tr("录音"), inner)
        record.setProperty("role", "h3")
        column.addWidget(record)
        self.recording = QLabel("", inner)
        self.recording.setProperty("role", "dim")
        self.recording.setWordWrap(True)
        column.addWidget(self.recording)
        self.pin = QPushButton("", inner)
        self.pin.clicked.connect(self._toggle_pin)
        column.addWidget(self.pin)
        self.drop = QPushButton(tr("删除这场会话"), inner)
        self.drop.setProperty("kind", "ghost")
        column.addWidget(self.drop)
        column.addStretch(1)
        self.setWidget(inner)
        keep_scrollbar(self)

    def refresh(self, session: dict, lines: list[dict], people: list[dict]) -> None:
        sid = self.sid = session["id"]
        rows = []
        for person in people:
            sub = tr("{n} 句", n=person["lines"])
            if person["pieces"]:
                sub += " · " + tr("切出 {n} 段", n=person["pieces"])
            if person["library"]:
                sub += "\n" + tr("已入声纹库")
            rows.append((person, sub))
        self.people.set_people(rows, sid)
        shown = {person["id"]: person for person, _sub in rows}
        unknown = sum(1 for x in lines if is_unmarked(x, shown))
        self.unknown.setText(tr("未标记 {n} 句", n=unknown) if unknown else "")
        for widget in (self.head, self.people, self.unknown):   # 只有自己说话时别留一块空白
            widget.setVisible(bool(rows or unknown))
        self.again.setVisible(any(x["channel"] == "speaker" for x in lines))
        self.talk.setVisible(bool(lines))
        self.voices.setVisible(any(x["channel"] == "speaker" for x in lines))
        size = sum(x["audio_bytes"] for x in lines)
        s = self.hub.ctx.settings
        if not size:
            text = (tr("本场没有保存录音") if s.history_audio
                    else tr("没有保存录音；要回放得在「记录设置」里打开"))
        elif session["pinned"]:
            text = tr("本场 {size} · 已收藏，不清理", size=size_label(size))
        elif s.history_keep_days > 0:
            text = tr("本场 {size} · 保留 {n} 天", size=size_label(size), n=s.history_keep_days)
        else:
            text = tr("本场 {size} · 不按天数清理", size=size_label(size))
        self.recording.setText(text)
        self.pin.setText(tr("取消收藏") if session["pinned"] else tr("收藏本场"))

    def _toggle_pin(self) -> None:
        store = self.hub.store
        session = None if store is None else store.session(self.sid)
        if store is not None and session is not None:
            store.set_pinned(self.sid, not session["pinned"])
            self.hub.changed.emit()


class Drawer(QWidget):
    """侧栏的抽屉：开合时只改自己的宽度，里面的面板宽度不变，字不会跟着重排。"""

    def __init__(self, panel: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.panel = panel
        panel.setParent(self)
        self.opened = True
        self.setFixedWidth(PANEL_W)
        self._slide = QVariantAnimation(self)
        self._slide.setDuration(SLIDE_MS)
        self._slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._slide.valueChanged.connect(lambda width: self.setFixedWidth(int(width)))
        self._slide.finished.connect(self._settle)

    def set_open(self, on: bool, animate: bool = True) -> None:
        self.opened = on
        self._slide.stop()
        target = PANEL_W if on else 0
        if not animate or not self.isVisible():
            self.setFixedWidth(target)
            self._settle()
            return
        start = self.width() if not self.isHidden() else 0
        self.setFixedWidth(start)
        self.show()
        self._slide.setStartValue(start)
        self._slide.setEndValue(target)
        self._slide.start()

    def _settle(self) -> None:
        self.setFixedWidth(PANEL_W if self.opened else 0)
        self.setVisible(self.opened)

    def resizeEvent(self, event) -> None:
        self.panel.setGeometry(0, 0, PANEL_W, self.height())
        super().resizeEvent(event)


class ChatView(QWidget):
    back = Signal()
    remedied = Signal(int, str)            # 后台补救解码出结果：(句子编号, 裸解码文字)

    def __init__(self, hub: Hub, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub = hub
        self.remedied.connect(self._apply_remedy)
        self.sid = ""
        self.filter: object = ALL
        self.limit = PAGE_SIZE
        #: 末尾先不画的句数：跳到一句很早的话时只画它附近，往下滚再补新的
        self.tail_cut = 0
        #: 展开了分段标记的句子
        self.editing: set[int] = set()
        self.bubbles: dict[int, tuple[str, QWidget]] = {}
        self.frames: dict[int, QFrame] = {}
        self.ears: dict[int, PlayButton] = {}
        self.ear_popup: QMenu | None = None
        #: 多选时选中了哪几句；None = 没在多选
        self.picked: set[int] | None = None
        self._picked_last = 0               # 按着 Shift 点时，从这一句选到那一句
        self.avatars: dict[int, Avatar] = {}
        self._playing: object = None
        self._hidden = 0                    # 更早的还有几句没画
        #: 读好的这一场：(场次, 库的版本) → (会话, 句子, 有编号的人, 本场的人)。没改动就不重读
        self._data: tuple[tuple, tuple] | None = None
        self._chips_key: tuple = ()         # 上次画筛选条、侧栏时的样子，没变就不重画
        self._panel_key: tuple = ()
        self._settling = 0                  # 正在重排：这期间的滚动不是用户滚的
        self.album = Album(self)
        self.photos: list[Photo] = []       # 这一场拍的照片

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        bar = QFrame(self)                      # 通栏顶栏：贴着上边和左右
        bar.setObjectName("ChatHead")
        head = QHBoxLayout(bar)
        head.setContentsMargins(14, 10, 14, 10)
        self.back_btn = icon_button("back", tr("返回会话列表"), self)
        self.back_btn.clicked.connect(self.back)
        head.addWidget(self.back_btn)
        self.title = ElidedLabel("", "h2", self)
        self.title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        head.addWidget(self.title)
        rename = icon_button("edit", tr("改名"), self)
        rename.setObjectName("RenameSession")
        rename.clicked.connect(lambda: hub.rename_session(self.sid))
        head.addWidget(rename)
        self.star = star_button(False, self)
        self.star.clicked.connect(lambda _c=False: self._toggle_star())
        head.addWidget(self.star)
        self.count = QLabel("", self)
        self.count.setProperty("role", "dim")
        head.addWidget(self.count)
        self.worlds_btn = QPushButton("", self)
        self.worlds_btn.setProperty("kind", "ghost")
        self.worlds_btn.clicked.connect(self._pick_world)
        self.worlds_btn.hide()
        head.addWidget(self.worlds_btn)
        #: 换世界的分隔条，按事件号找（跳转用）
        self.dividers: dict[int, QWidget] = {}
        #: 点开了名单的进房记录
        self.rooms_open: set[int] = set()
        head.addStretch(1)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText(tr("搜索原文和译文"))
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(220)
        head.addWidget(self.search)
        self.drawer: Drawer
        self.panel: SidePanel
        self.panel_btn = icon_button("expand", "", self)
        self.panel_btn.clicked.connect(lambda: self.set_panel(not self.drawer.opened))
        head.addWidget(self.panel_btn)
        column.addWidget(bar)

        chips = QScrollArea(self)
        chips.setWidgetResizable(True)
        chips.setFrameShape(QFrame.Shape.NoFrame)
        chips.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        chips.setObjectName("ChatChips")
        chips.setFixedHeight(48)
        holder = QWidget(chips)
        holder.setObjectName("ChatChipsBody")
        self.chips = QHBoxLayout(holder)
        self.chips.setContentsMargins(18, 8, 12, 8)
        self.chips.setSpacing(6)
        chips.setWidget(holder)

        body = QHBoxLayout()
        body.setSpacing(0)
        self.scroller = QScrollArea(self)
        self.scroller.setWidgetResizable(True)
        self.scroller.setFrameShape(QFrame.Shape.NoFrame)
        self.scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroller.setObjectName("ChatArea")         # 聊天区单独一个底色
        inner = ScrollBody(self.scroller)
        inner.setObjectName("ChatAreaBody")
        self.list = QVBoxLayout(inner)
        self.list.setContentsMargins(18, 12, 14, 12)
        self.list.setSpacing(10)
        self.scroller.setWidget(inner)
        self.scroller.verticalScrollBar().valueChanged.connect(self._on_scroll)
        talk = QVBoxLayout()                    # 筛选和聊天在左，侧栏从顶栏下面直接开始
        talk.setSpacing(0)
        talk.addWidget(chips)
        talk.addWidget(self.scroller, 1)
        self.pick_bar = PickBar(self)
        self.pick_bar.image.clicked.connect(lambda _c=False: self._picked_image())
        self.pick_bar.copy.clicked.connect(lambda _c=False: self._picked_copy())
        self.pick_bar.star.clicked.connect(lambda _c=False: self._picked_star())
        self.pick_bar.done.clicked.connect(lambda _c=False: self.stop_picking())
        talk.addWidget(self.pick_bar)
        body.addLayout(talk, 1)
        self.panel = SidePanel(hub, self)
        self.panel.drop.clicked.connect(lambda: hub.delete_session(self.sid, self.back.emit))
        self.panel.talk.clicked.connect(self.show_talk)
        self.panel.voices.clicked.connect(self.show_voices)
        self.drawer = Drawer(self.panel, self)
        body.addWidget(self.drawer)
        column.addLayout(body, 1)

        self._typing = QTimer(self)
        self._typing.setSingleShot(True)
        self._typing.setInterval(300)
        self._typing.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda _t: self._reset_window())
        hub.bar.playing_changed.connect(self._on_playing)
        self.set_panel(True, animate=False)

    def set_panel(self, on: bool, animate: bool = True) -> None:
        """右侧面板的开关只是一个图标按钮。"""
        self.drawer.set_open(on, animate)
        tip = tr("收起面板") if on else tr("展开面板")
        self.panel_btn.setToolTip(tip)
        self.panel_btn.setAccessibleName(tip)
        self.panel_btn.setIcon(icons.icon("expand" if on else "collapse", current_tokens().dim, 16))

    def open(self, sid: str, search: str = "") -> None:
        """`search`：在会话列表里搜着字点进来的，直接列出这一场里对得上的话。"""
        if sid != self.sid or search != self.search.text().strip():
            self.sid, self.filter, self.limit = sid, ALL, FIRST_SIZE
            self.tail_cut = 0
            self.editing = set()
            self.rooms_open = set()
            self.picked = None
            self._hidden = 0
            self.album.forget_waiting()
            self._clear_bubbles()
            self._set_search(search)
        self.refresh(to_bottom=True)
        if self._hidden or search:              # 侧栏要等补齐那次才画
            QTimer.singleShot(FILL_MS, self, lambda: self._fill(sid))

    def _set_search(self, text: str) -> None:
        self.search.blockSignals(True)
        self.search.setText(text)
        self.search.blockSignals(False)

    @property
    def _sifted(self) -> bool:
        """现在只列出一部分句子（搜索、按人筛选）：前后文看不到。"""
        return self.filter != ALL or bool(self.search.text().strip())

    def _fill(self, sid: str) -> None:
        """第一眼已经画出来了：补齐到平时的句数。"""
        if self.sid == sid and self.limit == FIRST_SIZE:
            self.limit = PAGE_SIZE
            self.refresh()

    def _load(self) -> tuple[dict, list[dict], dict[int, dict], list[dict]] | None:
        store = self.hub.store
        if store is None:
            return None
        key = (self.sid, store.revision)
        if self._data is None or self._data[0] != key:
            session = store.session(self.sid)
            if session is None:
                self._data = None
                return None
            lines = store.lines(self.sid)
            shown = {p["id"]: p for p in store.people() if p["number"]}
            people = store.session_people(self.sid, lines)
            # 「热词不是我说的」补救后变成空的句子不再显示（数据还在，取消标记就回来）
            lines = [x for x in lines if not (x["hotorig"] and not x["src"].strip())]
            self._data = (key, (session, lines, shown, people))
        return self._data[1]

    def _clear_bubbles(self) -> None:
        clear_layout(self.list)
        self.bubbles, self.frames, self.ears, self.avatars = {}, {}, {}, {}

    def _matches(self, line: dict, shown: dict[int, dict]) -> bool:
        text = self.search.text().strip().casefold()
        if text and text not in f"{line['src']} {line['dst']}".casefold():
            return False
        if self.filter == ALL:
            return True
        if self.filter == PHOTOS:
            return False
        if self.filter == STARRED:
            return bool(line.get("star"))
        if self.filter == NOTED:
            return bool(line.get("note"))
        if self.filter == SHAKY_ONLY:
            return history_analysis.confidence(line) == "shaky"
        if self.filter == ME:
            return line["channel"] == "mic"
        if line["channel"] == "mic":
            return False
        if self.filter == UNKNOWN:
            return is_unmarked(line, shown)
        return self.filter in [line["person"], *(p.get("person") for p in line["parts"])]

    def refresh(self, to_bottom: bool = False, anchor: int | None = None) -> None:
        """`anchor`：这一句重画后还停在屏幕上原来的高度；不给就盯住最上面看得见的那句。"""
        data = self._load()
        if data is None:
            self._clear_bubbles()
            return
        session, lines, shown, present = data
        # 下面显隐控件会让滚动条报「滚到顶了」，不挡住就会在重画途中再叠一页、整个重画
        self._settling += 1
        title = session_title(session, [p["name"] for p in present if p["name"]],
                              [x["src"] for x in lines[:40]])
        self.title.setText(title)
        self.title.setToolTip(escape(title))
        self.title.updateGeometry()
        when = f"{day_label(session['started'])} {clock(session['started'], False)}"
        self.count.setText(f"{when} · {tr('{n} 句', n=len(lines))}")
        self._show_star(bool(session["pinned"]))
        worlds = int(session.get("worlds") or 0)
        self.worlds_btn.setVisible(worlds > 1)
        self.worlds_btn.setText(tr("{n} 个世界", n=worlds) + " ▾")
        assert self._data is not None
        self.photos = self.hub.photos_of(session)
        s, look = self.hub.ctx.settings, (self._data[0], current_tokens(), len(self.photos))
        if self._chips_key != (look, self.filter):
            self._chips(lines, shown, present)
            self._chips_key = (look, self.filter)   # 画的时候可能退回「全部」
        panel = (look, s.history_audio, s.history_keep_days)
        first = self.limit == FIRST_SIZE and len(lines) > FIRST_SIZE
        if self._panel_key != panel and not first:      # 第一眼先让话出来，侧栏跟着补齐那次画
            self._panel_key = panel
            self.panel.refresh(session, lines, present)

        bar = self.scroller.verticalScrollBar()
        stick = anchor is None and (to_bottom or bar.value() >= bar.maximum() - 4)
        position = bar.value()
        if anchor is None and not stick:
            anchor = next((number for number, (_s, w) in self.bubbles.items()
                           if w.y() + w.height() > position), None)
        offset = self.bubbles[anchor][1].y() - position if anchor in self.bubbles else None
        matched = [line for line in lines if self._matches(line, shown)]
        self.tail_cut = max(0, min(self.tail_cut, len(matched) - 1))
        end = len(matched) - self.tail_cut
        visible = matched[max(0, end - self.limit):end]
        self._hidden = max(0, end - self.limit)
        old = self.bubbles
        self.bubbles, self.frames, self.ears, self.avatars = {}, {}, {}, {}
        keep: list[QWidget] = []
        for line in visible:
            number = line["id"]
            signature = self._signature(line, shown)
            cached = old.get(number)
            if cached is not None and cached[0] == signature:
                widget = cached[1]
            else:
                widget = self._bubble(line, shown)
            self.bubbles[number] = (signature, widget)
            self._register(number, widget)
            keep.append(widget)
        container = self.list.parentWidget()
        assert container is not None
        container.setUpdatesEnabled(False)
        while self.list.count():
            item = self.list.takeAt(0)
            stale = None if item is None else item.widget()
            if stale is not None and stale not in keep:
                stale.hide()
                stale.deleteLater()
        for widget in self._timeline(visible, keep):
            self.list.addWidget(widget)
            widget.show()
        self.list.addStretch(1)
        container.setUpdatesEnabled(True)
        self._on_playing(self._playing)
        self._show_picked()
        QTimer.singleShot(0, self, lambda: self._settle(stick, position, anchor, offset))

    # ---------- 换世界、进出和照片 ----------
    def _photo_row(self, shots: list[Photo]) -> PhotoRow:
        name, color = self.hub.look(None, "mic")            # 自己拍的，就像自己发出来的
        return PhotoRow(self.album, shots, self.hub.ctx.open_path,
                        self.jump_time if self.filter == PHOTOS else None,
                        self.scroller, (name, self.hub.letter(None, "mic"), color))

    def _timeline(self, lines: list[dict], bubbles: list[QWidget]) -> list[QWidget]:
        """气泡之间插上居中的提示和照片。按人筛选或搜索时只看话，不插。"""
        self.dividers = {}
        store = self.hub.store
        only_photos = self.filter == PHOTOS
        if (store is None or not (self.filter == ALL or only_photos)
                or self.search.text().strip()):
            return bubbles
        events = [e for e in store.events(self.sid) if not only_photos or e["kind"] == "world"]
        events += [{"ts": p.ts, "kind": "photo", "photo": p} for p in self.photos]
        events.sort(key=lambda e: e["ts"])
        if self._hidden and lines:                  # 更早的还没画出来，它们的提示也先不画
            events = [e for e in events if e["ts"] >= lines[0]["ts"]]
        if self.tail_cut and lines:                 # 后面的还没画出来，它们的提示也先不画
            events = [e for e in events if e["ts"] <= lines[-1]["ts"]]
        everything = store.events(self.sid)
        first = next((e["id"] for e in everything if e["kind"] == "world"), 0)
        people = rosters(everything)
        out: list[QWidget] = []
        group: list[dict] = []
        shots: list[Photo] = []

        def flush() -> None:
            if group:
                out.append(self._notice(presence_text(group)))
                group.clear()
            if shots:
                out.append(self._photo_row(shots))
                shots.clear()

        def place(event: dict) -> None:
            if event["kind"] == "photo":
                if shots and event["ts"] - shots[-1].ts > near:
                    flush()
                shots.append(event["photo"])
                return
            if event["kind"] != "world":
                if group and event["ts"] - group[0]["ts"] > GROUP_S:
                    flush()
                group.append(event)
                return
            flush()
            template = "进入「{world}」" if event["id"] == first else "移动到「{world}」"
            text = f"{clock(event['ts'], False)} · {tr(template, world=event['name'])}"
            if event["count"]:
                text += " · " + tr("房间里已有 {n} 人", n=event["count"])
            self.dividers[event["id"]] = self._room_notice(event["id"], text, people[event["id"]])
            out.append(self.dividers[event["id"]])

        near = PHOTOS_S if only_photos else GROUP_S
        at = 0
        for line, bubble in zip(lines, bubbles, strict=True):
            while at < len(events) and events[at]["ts"] <= line["ts"]:
                place(events[at])
                at += 1
            flush()
            out.append(bubble)
        for event in events[at:]:
            place(event)
        flush()
        return out

    def _notice(self, text: str) -> QLabel:
        label = QLabel(self.scroller.widget())
        label.setTextFormat(Qt.TextFormat.PlainText)    # 里面是别人起的名字
        label.setText(text)
        label.setProperty("role", "dim")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        return label

    def _ear_menu(self, ear: PlayButton, number: int, line: dict, label: str) -> None:
        """点耳朵：先选「仅自己听」还是「同时送进 CABLE」（让别人在 VRChat 里也听到）。"""
        from ..widgets.cable_button import ensure_cable

        menu = QMenu(ear)
        clip = [self.hub.line_clip(line, label)]
        menu.addAction(tr("仅自己听")).triggered.connect(
            lambda _c=False: self.hub.bar.play(clip))
        send = menu.addAction(tr("同时送进 CABLE（别人也听得到）"))
        send.triggered.connect(lambda _c=False: (
            self.hub.bar.play(clip, cable=True) if ensure_cable(self.hub.ctx) else None))
        self.ear_popup = menu                    # 测试和后续逻辑要拿得到它
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(ear.mapToGlobal(ear.rect().bottomLeft()))

    def _room_notice(self, visit: int, text: str, people: dict) -> RoomNotice:
        settings = self.hub.ctx.settings
        recording = settings.vrchat_roster_enabled and settings.vrchat_events_enabled
        notice = RoomNotice(text, people, recording, visit in self.rooms_open,
                            self.scroller.widget())
        notice.toggled.connect(
            lambda on, v=visit: self.rooms_open.add(v) if on else self.rooms_open.discard(v))
        notice.enable_requested.connect(self._record_rooms)
        return notice

    def _record_rooms(self) -> None:
        """名单面板里的「开始记名单」：两个开关一起打开。"""
        ctx = self.hub.ctx
        ctx.settings.vrchat_roster_enabled = ctx.settings.vrchat_events_enabled = True
        ctx.schedule_save()
        for key in ("vrchat_roster_enabled", "vrchat_events_enabled"):
            ctx.settings_changed.emit(key)
        journal = getattr(ctx.engine, "journal", None)
        if journal is not None:
            journal.roster.sync()
        ctx.flash(tr("已开启：之后进的房间会记下名单"))
        self.refresh()

    def _pick_world(self) -> None:
        store = self.hub.store
        if store is None:
            return
        menu = QMenu(self)
        for part in store.world_segments(self.sid):
            action = menu.addAction(segment_label(part).replace("&", "&&"))
            action.triggered.connect(lambda _c=False, p=part: self.jump_to(p))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.worlds_btn.mapToGlobal(self.worlds_btn.rect().bottomLeft()))

    def jump_to(self, part: dict) -> None:
        store = self.hub.store
        if store is None:
            return
        self.filter = ALL
        self._set_search("")
        self._show_around(part["start"])
        self.refresh()
        QTimer.singleShot(0, self, lambda: self._scroll_to(part["id"]))

    def _scroll_to(self, event: int) -> None:
        label = self.dividers.get(event)
        if label is not None:
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.scroller.verticalScrollBar().setValue(label.y())

    def _settle(self, stick: bool, position: int, anchor: int | None,
                offset: int | None) -> None:
        """排版算完了，把滚动条放回该在的地方。"""
        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        bar = self.scroller.verticalScrollBar()
        if stick:
            bar.setValue(bar.maximum())
        elif anchor in self.bubbles and offset is not None:
            widget = self.bubbles[anchor][1]
            bar.setValue(widget.y() - offset)
            if anchor in self.editing:              # 刚展开的分段尽量露全
                self.scroller.ensureWidgetVisible(widget, 0, 0)
        else:
            bar.setValue(position)
        self._settling -= 1

    def _show_star(self, on: bool) -> None:
        tokens = current_tokens()
        tip = tr("取消收藏") if on else tr("收藏（录音不会被自动清理）")
        self.star.setChecked(on)
        self.star.setToolTip(tip)
        self.star.setAccessibleName(tip)
        self.star.setIcon(icons.icon("star_on" if on else "star",
                                     tokens.warn if on else tokens.dim, 16))

    def _toggle_star(self) -> None:
        store = self.hub.store
        session = None if store is None else store.session(self.sid)
        if session is not None:
            self.hub.set_favorite(self.sid, not session["pinned"])

    def _reset_window(self) -> None:
        self.tail_cut = 0
        if self.filter == PHOTOS:               # 搜的是说过的话，照片里没有
            self.filter = ALL
        if not self.search.text().strip() and self.bubbles and self.filter == ALL:
            self.jump_line(self._top_line())    # 清掉搜索：停在刚才看的那句，露出前后文
            return
        self._typing.start()

    def _top_line(self) -> int:
        """屏幕上最上面看得见的那句的编号。"""
        top = self.scroller.verticalScrollBar().value()
        return next((number for number, (_s, w) in self.bubbles.items()
                     if w.y() + w.height() > top), next(iter(self.bubbles)))

    def _on_scroll(self, value: int) -> None:
        """滚到最上面自动接上更早的句子，滚到最下面接上更新的，眼前看的那句不动。"""
        if self._settling:
            return
        bar = self.scroller.verticalScrollBar()
        if self.tail_cut and value >= bar.maximum() - LOAD_AT_PX and self.bubbles:
            last = list(self.bubbles)[-1]
            self.tail_cut = max(0, self.tail_cut - PAGE_SIZE)
            self.refresh(anchor=last)
            return
        if self._hidden <= 0 or value > LOAD_AT_PX:
            return
        self.limit += PAGE_SIZE
        self.refresh()

    def _show_around(self, ts: float) -> int:
        """只画时刻 `ts` 附近的一小段（前 15 句、后 25 句），返回第一句不早于它的那句的编号。"""
        store = self.hub.store
        lines = [] if store is None else store.lines(self.sid)
        if not lines:
            return 0
        at = next((i for i, x in enumerate(lines) if x["ts"] >= ts), len(lines) - 1)
        last = min(len(lines), at + 26)
        self.tail_cut = len(lines) - last
        self.limit = min(PAGE_SIZE, last)
        return int(lines[at]["id"])

    def _signature(self, line: dict, shown: dict[int, dict]) -> str:
        ids = [line["person"], *(p.get("person") for p in line["parts"])]
        people = [(i, shown[i]["name"], shown[i]["number"]) for i in ids if i in shown]
        parts = [(p["s"], p["e"], p.get("person"), p.get("text")) for p in line["parts"]]
        return json.dumps([line["src"], line["dst"], line["audio"], people, parts,
                           line["id"] in self.editing, line.get("star"), line.get("note"),
                           history_analysis.confidence(line), line.get("score"),
                           self._sifted, self.search.text().strip()],
                          ensure_ascii=False)

    def _chips(self, lines: list[dict], shown: dict[int, dict], present: list[dict]) -> None:
        clear_layout(self.chips)
        mine = sum(1 for x in lines if x["channel"] == "mic")
        unknown = sum(1 for x in lines if is_unmarked(x, shown))
        entries: list[tuple[object, str]] = [(ALL, tr("全部"))]
        if self.photos:
            entries.append((PHOTOS, f"{tr('照片')} · {len(self.photos)}"))
        for person in present:
            total = person["lines"] + person["pieces"]
            entries.append((person["id"], f"{self.hub.look(person)[0]} · {total}"))
        if unknown:
            entries.append((UNKNOWN, f"{tr('未标记')} · {unknown}"))
        if mine:
            entries.append((ME, f"{tr('我')} · {mine}"))
        for mark, caption, count in (
                (STARRED, tr("★ 星标"), sum(1 for x in lines if x.get("star"))),
                (NOTED, tr("批注"), sum(1 for x in lines if x.get("note"))),
                (SHAKY_ONLY, tr("存疑"), sum(
                    1 for x in lines if history_analysis.confidence(x) == "shaky"))):
            if count:
                entries.append((mark, f"{caption} · {count}"))
        if self.filter not in [key for key, _label in entries]:
            self.filter = ALL
        for key, label in entries:
            button = QPushButton(label.replace("&", "&&"), self)
            button.setProperty("kind", "chip")
            button.setCheckable(True)
            button.setChecked(key == self.filter)
            button.clicked.connect(lambda _c=False, k=key: self.set_filter(k))
            self.chips.addWidget(button)
        self.chips.addStretch(1)

    def set_filter(self, key: object) -> None:
        self.filter, self.limit, self.tail_cut = key, PAGE_SIZE, 0
        self.refresh(to_bottom=True)

    def _register(self, number: int, widget: QWidget) -> None:
        """沿用旧气泡时也要认得它里面的几样东西。"""
        frame = widget.findChild(QFrame, "BubbleFrame")
        if isinstance(frame, QFrame):
            self.frames[number] = frame
        ear = widget.findChild(PlayButton, "Ear")
        if isinstance(ear, PlayButton):
            self.ears[number] = ear
        avatar = widget.findChild(Avatar, "Pick")
        if isinstance(avatar, Avatar):
            self.avatars[number] = avatar

    # ---------- 气泡 ----------
    def _bubble(self, line: dict, shown: dict[int, dict]) -> QWidget:
        number, mine = line["id"], line["channel"] == "mic"
        person = shown.get(line["person"])
        holder = QWidget(self.scroller.widget())
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        # 切出段的句子：头像和名字跟着段上标的人走
        split = not mine and person is None and bool(line["parts"])
        found = line_people(line, shown) if split else []
        mixed = split and bool(line["audio"])               # 有录音才能展开分段
        faces = [(shown.get(pid) if pid else None) for pid in found]
        looks = [self.hub.look(p) for p in faces] if faces else [
            self.hub.look(person, line["channel"])]
        names = [(n, c) for n, c in looks if n]
        name = "、".join(n for n, _c in names)
        complete = bool(name) and None not in found
        if len(faces) > 1:
            avatar: Avatar = AvatarStack(
                [(self.hub.letter(p), c) for p, (_n, c) in zip(faces, looks, strict=True)][:4],
                30, holder)
        else:
            first = faces[0] if faces else person
            avatar = Avatar(self.hub.letter(first, line["channel"]), looks[0][1], 30, holder)
        if not mine:                            # 点头像 = 指认这句是谁说的
            if mixed:
                avatar.set_clickable(tr("点头像展开分段标记"))
                avatar.clicked.connect(lambda: self.toggle_editor(number))
            else:
                current = line["person"] if person else None
                avatar.set_clickable(tr("点头像指认是谁"))
                avatar.clicked.connect(lambda a=avatar, c=current: self.hub.person_menu(
                    a, self.sid, c,
                    lambda p, n="": self.hub.assign(number, p, name=n),
                    a.mapToGlobal(QPoint(0, a.height())), line.get("ts")))
            avatar.setObjectName("Pick")
        column = QVBoxLayout()
        column.setSpacing(3)

        head = QHBoxLayout()
        head.setSpacing(8)
        if mine:
            head.addStretch(1)
        for text, color in names:
            who = text_label(text, "dim", holder)
            who.setStyleSheet(f"color: {color}; background: transparent;")
            head.addWidget(who)
        stamp = QLabel(time.strftime("%H:%M:%S", time.localtime(line["ts"])), holder)
        stamp.setProperty("role", "dim")
        head.addWidget(stamp)
        if line["parts"] and line["audio"]:
            head.addWidget(self._mixed_button(holder, line))
        trust = history_analysis.confidence(line)
        if trust == "shaky":
            score = line.get("score")
            chip = QLabel(tr("存疑") if score is None else tr("存疑 {s}", s=f"{score:.2f}"), holder)
            chip.setObjectName("Shaky")
            chip.setStyleSheet(f"color: {current_tokens().warn}; background: transparent;")
            chip.setToolTip(tr("这句认成这个人的把握不高，点头像可以改"))
            head.addWidget(chip)
        if self._sifted:
            around = QPushButton(tr("看前后说了什么"), holder)
            around.setObjectName("Around")
            around.setProperty("kind", "link")
            around.clicked.connect(lambda _c=False: self.jump_line(number))
            head.addWidget(around)
        if line.get("star"):
            mark = QLabel("★", holder)
            mark.setObjectName("LineStar")
            mark.setStyleSheet(f"color: {current_tokens().warn}; background: transparent;")
            head.addWidget(mark)
        if not mine:
            head.addStretch(1)
        column.addLayout(head)

        role = "bubbleMe" if mine else ("bubble" if complete else "bubbleUnknown")
        frame = QFrame(holder)
        frame.setProperty("role", role)
        frame.setObjectName("BubbleFrame")
        frame.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        frame.customContextMenuRequested.connect(
            lambda pos, f=frame, ln=line: self._copy_menu(f, ln, f.mapToGlobal(pos)))
        inside = QVBoxLayout(frame)
        inside.setContentsMargins(BUBBLE_PAD, 8, BUBBLE_PAD, 8)
        inside.setSpacing(4)
        labels = [text_label(line["src"], "body", frame, wrap=True)]
        if line["dst"]:
            labels.append(text_label(line["dst"], "dim", frame, wrap=True))
        for part in labels:
            mark_found(part, self.search.text().strip())
            inside.addWidget(part)
        _hug(frame, labels)
        said = QHBoxLayout()
        said.setSpacing(4)
        if mine:
            said.addStretch(1)
        said.addWidget(frame, 1000)             # 先让气泡长到字那么宽，剩下的才是空白
        if not mine:
            said.addStretch(1)
        if line["audio"]:
            label = name or tr("未标记")
            ears: list[PlayButton] = []
            ear = PlayButton(self.hub.bar, number,
                             lambda: self._ear_menu(ears[0], number, line, label),
                             tr("回放这句"), holder, idle="ear")
            ears.append(ear)
            ear.setObjectName("Ear")
            said.insertWidget(said.indexOf(frame) + (0 if mine else 1), ear, 0,
                              Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(said)
        if line.get("note"):
            note = text_label("✎ " + str(line["note"]), "dim", holder, wrap=True)
            note.setObjectName("LineNote")
            note.setStyleSheet(f"color: {current_tokens().warn}; background: transparent;")
            column.addWidget(note)
        if line.get("hot"):
            tag = (tr("✓ 已确认是口述热词") if line["hot"] == SPOKEN
                   else tr("✗ 已标为热词不是我说的"))
            mark = text_label(tag, "dim", holder, wrap=True)
            mark.setObjectName("LineHotMark")
            column.addWidget(mark)
        if line["parts"] and line["audio"] and number in self.editing:
            # 分段只在按下多人按钮后露出来
            column.addWidget(SegmentList(self.hub, self.sid, line, holder))

        if mine:
            row.addStretch(3)
            row.addLayout(column, 7)
            row.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)
        else:
            row.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)
            row.addLayout(column, 7)
            row.addStretch(3)
        return holder

    # ---------- 右键复制 ----------
    def _copy_menu(self, frame: QFrame, line: dict, at: QPoint) -> None:
        """气泡上右键：复制原文、译文或两者；复制后气泡闪一下，状态栏提示。"""
        src, dst = str(line.get("src") or ""), str(line.get("dst") or "")
        frame.setProperty("copied", "menu")             # 菜单开着时一直标出是哪一句
        restyle(frame)
        menu = QMenu(frame)
        choices = [(tr("复制原文"), src)] if src else []
        if dst:
            choices.append((tr("复制译文"), dst))
        if src and dst:
            choices.append((tr("复制原文和译文"), f"{src}\n{dst}"))
        for label, text in choices:
            menu.addAction(label).triggered.connect(
                lambda _c=False, t=text, f=frame: self._copied(f, t))
        if choices:
            menu.addSeparator()
        number = line["id"]
        if src:
            menu.addAction(tr("多选…")).triggered.connect(
                lambda _c=False: self.start_picking(number))
            menu.addAction(tr("把这句做成图片…")).triggered.connect(
                lambda _c=False: show_talk_image(self.hub, self.sid, [number]))
            if line["channel"] == "mic":
                menu.addAction(tr("存为常用语")).triggered.connect(
                    lambda _c=False: phrase_menu.keep(self.hub.ctx, src))
        add_line_actions(self.hub.ctx, menu, line["channel"] == "mic", src, dst)
        menu.addAction(tr("取消星标") if line.get("star") else tr("加星标")).triggered.connect(
            lambda _c=False: self.set_star(number, not line.get("star")))
        menu.addAction(tr("编辑批注…") if line.get("note") else tr("添加批注…")).triggered.connect(
            lambda _c=False: self.edit_note(number))
        if line.get("note"):
            menu.addAction(tr("删除批注")).triggered.connect(
                lambda _c=False: self.set_note(number, ""))
        self._hotword_actions(menu, line)
        menu.aboutToHide.connect(lambda f=frame: self._unmark(f))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(at)

    # ---------- 多选 ----------
    def start_picking(self, number: int) -> None:
        self.picked, self._picked_last = {number}, number
        self._show_picked()

    def stop_picking(self) -> None:
        self.picked = None
        self._show_picked()

    def toggle_pick(self, number: int, through: bool = False) -> None:
        """`through`：按着 Shift 点，从上次点的那句一直选到这句。"""
        if self.picked is None:
            return
        shown = list(self.bubbles)
        if through and self._picked_last in shown and number in shown:
            a, b = sorted((shown.index(self._picked_last), shown.index(number)))
            self.picked.update(shown[a:b + 1])
        else:
            self.picked ^= {number}
        self._picked_last = number
        self._show_picked()

    def _show_picked(self) -> None:
        sync_covers({number: widget for number, (_s, widget) in self.bubbles.items()},
                    self.picked, self.toggle_pick)
        self.pick_bar.show_count(None if self.picked is None else len(self.picked), MOST)

    def _picked_lines(self) -> list[dict]:
        """选中的几句，按说的先后；搜索、筛选后看不见的也算。"""
        data = self._load()
        picked = self.picked or set()
        return [] if data is None else [line for line in data[1] if line["id"] in picked]

    def _picked_image(self) -> None:
        show_talk_image(self.hub, self.sid, [line["id"] for line in self._picked_lines()])

    def _picked_copy(self) -> None:
        rows = [text for line in self._picked_lines()
                for text in dict.fromkeys((str(line["src"] or ""), str(line["dst"] or ""))) if text]
        if set_clipboard("\n".join(rows)):
            self.hub.ctx.flash(tr("已复制"))

    def _picked_star(self) -> None:
        store = self.hub.store
        lines = self._picked_lines()
        if store is None or not lines:
            return
        on = not all(line.get("star") for line in lines)    # 都加过了就是取消
        for line in lines:
            store.update_line(line["id"], star=1 if on else 0)
        self.refresh()

    def _hotword_actions(self, menu: QMenu, line: dict) -> None:
        """句子里有当前热词（或已标过）时，给两个反馈：确认是口述 / 不是我说的。"""
        vocab = split_hotwords(self.hub.ctx.settings.hotwords)
        mark = int(line.get("hot") or 0)
        if not mark and not hotwords_in(str(line.get("src") or ""), vocab):
            return
        number = line["id"]
        menu.addSeparator()
        if mark != SPOKEN:
            menu.addAction(tr("确认是口述热词")).triggered.connect(
                lambda _c=False: self.set_hot(number, SPOKEN))
        if mark != ECHO:
            menu.addAction(tr("热词不是我说的")).triggered.connect(
                lambda _c=False: self.set_hot(number, ECHO))
        if mark:
            menu.addAction(tr("取消热词标记")).triggered.connect(
                lambda _c=False: self.set_hot(number, 0))

    def set_hot(self, number: int, mark: int) -> None:
        store = self.hub.store
        if store is None:
            return
        set_mark(store, number, mark, split_hotwords(self.hub.ctx.settings.hotwords))
        self._push_spans()
        self.refresh(anchor=number)
        if mark == ECHO:
            self._start_remedy(number)

    def _push_spans(self) -> None:
        """标记变了，识别器那边的口述时长范围马上跟着更新。"""
        engine = self.hub.ctx.engine
        if engine is not None:
            try:
                engine.apply_hotwords()
            except Exception:  # noqa: BLE001 - 只是刷新范围，失败不打扰用户
                pass

    def _start_remedy(self, number: int) -> None:
        """「热词不是我说的」：后台不带热词再解一遍这句的录音，结果回来后换进去。"""
        store = self.hub.store
        engine = self.hub.ctx.engine
        asr = getattr(engine, "asr", None)
        if store is None or asr is None or not hasattr(asr, "transcribe_bare"):
            return
        pcm = store.load_audio(number)
        if pcm is None:
            return

        def work() -> None:
            try:
                text = asr.transcribe_bare(pcm)
            except Exception:  # noqa: BLE001 - 解不出来就只留标记
                return
            self.remedied.emit(number, text)
        threading.Thread(target=work, name="hotword-remedy", daemon=True).start()

    def _apply_remedy(self, number: int, text: str) -> None:
        store = self.hub.store
        line = None if store is None else store.line(number)
        if store is None or line is None or line.get("hot") != ECHO:
            return                              # 解码期间用户已改了标记
        if not remedy(store, number, text):
            return
        self.refresh(anchor=number)
        note = (tr("已改用不带热词的识别结果") if text.strip()
                else tr("这句没有听出内容，已从历史里隐藏"))
        self.hub.ctx.offer(note, tr("撤销"), lambda: self._undo_remedy(number))

    def _undo_remedy(self, number: int) -> None:
        store = self.hub.store
        if store is not None and undo_remedy(store, number):
            self.refresh(anchor=number)

    def set_star(self, number: int, on: bool) -> None:
        store = self.hub.store
        if store is not None:
            store.update_line(number, star=1 if on else 0)
            self.refresh(anchor=number)

    def set_note(self, number: int, text: str) -> None:
        store = self.hub.store
        if store is not None:
            store.update_line(number, note=text.strip()[:500])
            self.refresh(anchor=number)

    def edit_note(self, number: int) -> None:
        store = self.hub.store
        line = None if store is None else store.line(number)
        if line is None:
            return
        text, ok = QInputDialog.getMultiLineText(
            self, tr("批注"), tr("给这一句写点备注（只存在本机）："), str(line.get("note") or ""))
        if ok:
            self.set_note(number, text)

    # ---------- 分析窗口 ----------
    def show_talk(self) -> None:
        dialog = TalkDialog(self.hub, self.sid, self.window())
        dialog.jump.connect(self.jump_line)
        dialog.exec()

    def show_voices(self) -> None:
        VoiceDialog(self.hub, self.sid, self.window()).exec()

    def jump_time(self, ts: float) -> None:
        """跳到某个时刻正在说的那句。"""
        number = self._show_around(ts)
        if number:
            self.jump_line(number)

    def jump_line(self, number: int) -> None:
        """跳到某一句：清掉筛选和搜索，只画它附近一小段，滚过去并闪一下。"""
        store = self.hub.store
        if store is None:
            return
        line = store.line(number)
        if line is None:
            return
        self.filter = ALL
        self._set_search("")
        self._show_around(line["ts"])
        self.refresh()

        def go() -> None:
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            entry = self.bubbles.get(number)
            frame = self.frames.get(number)
            if entry is None:
                return
            self.scroller.verticalScrollBar().setValue(max(0, entry[1].y() - 40))
            if frame is not None:
                self._copied_flash(frame)

        QTimer.singleShot(0, self, go)

    def _copied_flash(self, frame: QFrame) -> None:
        frame.setProperty("copied", "done")
        restyle(frame)

        def settle() -> None:
            try:
                frame.setProperty("copied", "")
                restyle(frame)
            except RuntimeError:
                pass

        QTimer.singleShot(900, settle)

    @staticmethod
    def _unmark(frame: QFrame) -> None:
        try:
            if frame.property("copied") == "menu":
                frame.setProperty("copied", "")
                restyle(frame)
        except RuntimeError:                            # 气泡已经随刷新销毁
            pass

    def _copied(self, frame: QFrame, text: str) -> None:
        QApplication.clipboard().setText(text)
        self.hub.ctx.flash(tr("已复制：{what}", what=text.replace("\n", " ")[:40]))
        try:
            frame.setProperty("copied", "done")
            restyle(frame)
        except RuntimeError:
            return

        def settle() -> None:
            try:
                frame.setProperty("copied", "")
                restyle(frame)
            except RuntimeError:
                pass

        QTimer.singleShot(700, settle)

    def _mixed_button(self, holder: QWidget, line: dict) -> QPushButton:
        """多人混在一起的句子：一个双人图标加段数，展开着就是按下状态。"""
        number = line["id"]
        count = sum(1 for p in line["parts"] if p["kind"] == "voice")
        button = QPushButton(str(count), holder)
        button.setProperty("kind", "chip")
        button.setCheckable(True)
        button.setChecked(number in self.editing)
        button.setIcon(icons.icon("people", current_tokens().dim, 14))
        tip = (tr("收起标记") if number in self.editing
               else tr("多人混在一起 · 切出 {n} 段，手动标记", n=count))
        button.setToolTip(tip)
        button.setAccessibleName(tip)
        button.clicked.connect(lambda _c=False: self.toggle_editor(number))
        button.setObjectName("MixedToggle")
        return button

    def toggle_editor(self, number: int) -> None:
        """一次只展开一句：开新的，原来那句自己收回去。"""
        self.editing = set() if number in self.editing else {number}
        self.refresh(anchor=number)

    def _on_playing(self, key: object) -> None:
        if isinstance(key, tuple):              # 放的是某一句里的一段
            key = key[1] if key[0] == "seg" else None
        self._playing = key
        for number, frame in self.frames.items():
            on = number == key
            if bool(frame.property("playing")) != on:
                frame.setProperty("playing", on)
                restyle(frame)
