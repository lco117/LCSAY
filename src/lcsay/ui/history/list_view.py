"""会话列表：两种样子。卡片按天分组，带按人分色的热闹程度；列表一场一行，带发言占比。"""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass
from html import escape

from PySide6.QtCore import QEvent, QObject, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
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
from ..dialogs.ask_card import show_summary
from ..speaker_names import ME_COLOR, UNKNOWN_COLOR
from ..theme import current_tokens
from ..widgets.controls import Combo
from ..widgets.segment_row import SegmentRow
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
    snippet,
    star_button,
    text_label,
)
from .hub import Hub
from .page_card import show_page_card
from .player import PlayButton
from .video_card import ask_video

log = logging.getLogger("ui.history")

PAGE_SIZE = 40
CONTENT_W = 1100              # 内容最宽这么多，窗口再宽就居中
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
#: 表头上能拖的列（图标列和吃剩余宽度的名称列不能直接拖）
RESIZABLE = (1, 3, 4, 5, 6, 7)
MIN_COL_W, MAX_COL_W, MIN_NAME_W = 28, 500, 120
GRIP_W = 9


class _ListBody(ScrollBody):
    """列表样式的行不换行，最小高度就是真实高度：窗口矮了就滚动，不能把每一行压扁。
    卡片样式里有换行文字，仍然不报最小高度（见 ScrollBody）。"""

    rows_mode = False

    def minimumSizeHint(self) -> QSize:
        return QWidget.minimumSizeHint(self) if self.rows_mode else super().minimumSizeHint()


class ColumnGrip(QWidget):
    """表头里两列之间的拖动条：按住左右拖改宽度，双击恢复默认。"""

    def __init__(self, parent: QWidget, column: int, sign: int, view: SessionList) -> None:
        super().__init__(parent)
        self.column, self.sign, self.view = column, sign, view
        self._origin = 0
        self._start = 0
        self._hover = False
        self.setFixedWidth(GRIP_W)
        self.setCursor(Qt.CursorShape.SplitHCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        color = QColor(current_tokens().accent if self._hover else current_tokens().border)
        painter.fillRect(self.width() // 2, 4, 1, max(0, self.height() - 8), color)

    def enterEvent(self, _event) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, _event) -> None:
        self._hover = False
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = int(event.globalPosition().x())
            self._start = self.view.column_width(self.column)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            delta = int(event.globalPosition().x()) - self._origin
            self.view.set_column_width(self.column, self._start + self.sign * delta, save=False)

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        self.view.save_column_widths()

    def mouseDoubleClickEvent(self, _event: QMouseEvent) -> None:
        self.view.set_column_width(self.column, COLUMNS[self.column][1], force=True)
        self.view.save_column_widths()


@dataclass
class Speaker:
    key: tuple[str, int]
    name: str
    letter: str
    color: str
    lines: float
SINCE = (("全部", 0), ("7 天", 7), ("30 天", 30), ("今年", -1))      # -1 = 从今年 1 月 1 日起


def since_ts(days: int, now: float | None = None) -> float:
    if not days:
        return 0.0
    now = time.time() if now is None else now
    local = time.localtime(now)
    if days < 0:
        return time.mktime((local.tm_year, 1, 1, 0, 0, 0, 0, 0, -1))
    midnight = now - (local.tm_hour * 3600 + local.tm_min * 60 + local.tm_sec)
    return midnight - (days - 1) * DAY_S


def group_by_room(sessions: list[dict]) -> list[dict]:
    """同一个房间（世界）的会话挨在一起；认出房间的组在前（按最近一场排），
    没认出房间的归成最后一组「没认出房间」；组内都是新的在前。

    每个会话多一个 `_group`：「房间名 · N 场」。
    """
    groups: dict[str, list[dict]] = {}
    for item in sessions:
        groups.setdefault(str(item.get("world") or "").strip(), []).append(item)
    ordered = sorted(groups.items(),
                     key=lambda kv: (not kv[0], -max(i["started"] for i in kv[1])))
    out: list[dict] = []
    for name, items in ordered:
        title = name or tr("没认出房间")
        label = tr("{room} · {n} 场", room=title, n=len(items))
        for item in sorted(items, key=lambda i: -i["started"]):
            out.append({**item, "_group": label})
    return out


class SessionList(QWidget):
    #: 点开一场：（会话号, 正在搜的字；这场的话里没有就是空串）
    opened = Signal(str, str)
    voices_requested = Signal()
    settings_requested = Signal()
    import_requested = Signal()
    export_requested = Signal(list)      # 要导出的会话 id；空表 = 全部
    _loaded = Signal(object, object)     # 后台查好了：(查之前的 `_state`, 数据)

    def __init__(self, hub: Hub, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub = hub
        self.limit = PAGE_SIZE
        self.cards: dict[str, ClickFrame] = {}
        self.hits: set[str] = set()             # 搜字时，说过这几个字的那几场
        self._drawn: tuple | None = None            # 上次画列表时的 `_state`
        self._loading = self._again = False         # 后台正在查；查的时候又有人要刷新
        #: 会话 → (画它时的 `_look`, 卡片)
        self._kept: dict[str, tuple[tuple, ClickFrame]] = {}
        self._voices: dict[str, list] = {}          # 留着引用：`_look` 按对象比，不能被回收重用
        self._loaded.connect(self._on_loaded)
        self.picking = False                        # 多选模式：点一下是勾选，不是打开
        self.picked: set[str] = set()
        self._photos: dict[str, int] = {}       # 这一次画列表时，各场拍了几张照片
        self.columns = 0
        self._days: list[tuple[QGridLayout, list[ClickFrame]]] = []
        self.rows: list[list[QWidget]] = []         # 列表样式的各行单元格（含表头）
        self._grips: list[ColumnGrip] = []
        self._head: QFrame | None = None
        # 整个视图（标题、筛选、列表）都装在一张滚动区里：滚动条贴着窗口右边，
        # 标题那几行也跟着内容一起往上滚走
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area = scroll
        inner = _ListBody(scroll)
        self._body = inner
        scroll.setWidget(inner)
        outer.addWidget(scroll)
        column = QVBoxLayout(inner)
        self._column = column
        self._pad()
        column.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel(tr("会话历史"), self)
        title.setProperty("role", "h1")
        head.addWidget(title)
        self.usage = QLabel("", self)
        self.usage.setProperty("role", "dim")
        head.addWidget(self.usage)
        head.addStretch(1)
        column.addLayout(head)

        tools = QHBoxLayout()                       # 和搜索框、筛选按钮放同一行
        tools.setSpacing(8)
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
        tools.addWidget(seg)
        self._paint_views()
        tools.addSpacing(8)
        voices = QPushButton(tr("声纹库"), self)
        voices.clicked.connect(self.voices_requested)
        tools.addWidget(voices)
        setup = QPushButton(tr("记录设置"), self)
        setup.clicked.connect(self.settings_requested)
        tools.addWidget(setup)
        self.more = icon_button("more", tr("更多"), self)     # 导入 / 导出 / 多选导出
        self.more.clicked.connect(self._tools_menu)
        tools.addWidget(self.more)

        filters = QHBoxLayout()
        self.person = Combo(self)
        self.person.setMinimumWidth(150)
        self.since = Combo(self)
        for label, days in SINCE:
            self.since.addItem(tr(label), days)
        self.favorite = QPushButton(tr("只看收藏"), self)
        self.favorite.setProperty("kind", "chip")
        self.favorite.setCheckable(True)
        self.group = QPushButton(tr("按房间归类"), self)      # 卡片和列表都管用
        self.group.setProperty("kind", "chip")
        self.group.setCheckable(True)
        self.group.setChecked(bool(hub.ctx.settings.history_group_rooms))
        self.group.toggled.connect(self._toggle_group)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText(tr("搜索会话名、#编号、人名、原文和译文"))
        self.search.setClearButtonEnabled(True)
        self.filter_button = QPushButton(self)       # 人物、时间、收藏、归类都收在这里
        self.filter_button.setIcon(icons.icon("filter", current_tokens().text, 16, 1.8))
        self.filter_button.setFixedSize(34, 34)
        self.filter_button.setToolTip(tr("筛选"))
        self.filter_button.setAccessibleName(tr("筛选"))
        self.filter_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.filter_badge = QLabel("", self.filter_button)      # 右上角的数字：开了几项筛选
        self.filter_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.filter_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.filter_badge.hide()
        self.filter_panel = self._build_filter_panel()
        self.filter_button.clicked.connect(self._open_filters)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.filter_button)
        filters.addLayout(tools)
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

        self.list = QVBoxLayout()
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(10)
        column.addLayout(self.list, 1)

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
        menu.addAction(tr("给录像配字幕…")).triggered.connect(
            lambda: ask_video(self.hub.ctx, self))
        menu.addSeparator()
        menu.addAction(tr("导入会话…")).triggered.connect(self.import_requested)
        menu.addAction(tr("导出全部会话…")).triggered.connect(
            lambda: self.export_requested.emit([]))
        menu.addSeparator()
        label = tr("结束选择") if self.picking else tr("选择多场导出")
        menu.addAction(label).triggered.connect(lambda: self.set_picking(not self.picking))
        # 菜单右缘对齐「···」按钮，免得伸出窗口右边
        left = self.more.width() - menu.sizeHint().width()
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.more.mapToGlobal(QPoint(left, self.more.height())))

    def _build_filter_panel(self) -> QFrame:
        """漏斗按钮弹出的面板：弹出时点外面就收起。原来的下拉和开关留着当数据源（藏起来），
        面板上的分段按钮和它们双向同步。"""
        tokens = current_tokens()
        panel = QFrame(self, Qt.WindowType.Popup)
        panel.setObjectName("FilterPanel")
        panel.setStyleSheet(
            f"#FilterPanel{{background:{tokens.surface};border:1px solid {tokens.border};"
            "border-radius:12px;}")
        panel.setFixedWidth(340)
        column = QVBoxLayout(panel)
        column.setContentsMargins(16, 14, 16, 12)
        column.setSpacing(6)

        def caption(text: str) -> None:
            label = QLabel(tr(text), panel)
            label.setProperty("role", "hint")
            column.addWidget(label)

        for hidden in (self.since, self.favorite, self.group):
            hidden.setParent(panel)
            hidden.hide()
        caption("人物")
        self.person.setParent(panel)
        column.addWidget(self.person)

        caption("时间")
        since = SegmentRow([(str(days), tr(label)) for label, days in SINCE], panel)
        since.picked.connect(lambda key: self.since.setCurrentIndex(
            max(0, self.since.findData(int(key)))))
        self.since.currentIndexChanged.connect(
            lambda _i: since.select(str(self.since.currentData() or 0)))
        since.select(str(self.since.currentData() or 0))
        column.addWidget(since)

        caption("范围")
        scope = SegmentRow([("all", tr("全部")), ("fav", tr("只看收藏"))], panel)
        scope.picked.connect(lambda key: self.favorite.setChecked(key == "fav"))
        self.favorite.toggled.connect(lambda on: scope.select("fav" if on else "all"))
        scope.select("fav" if self.favorite.isChecked() else "all")
        column.addWidget(scope)

        caption("归类")
        rooms = SegmentRow([("off", tr("不归类")), ("on", tr("按房间归类"))], panel)
        rooms.picked.connect(lambda key: self.group.setChecked(key == "on"))
        self.group.toggled.connect(lambda on: rooms.select("on" if on else "off"))
        rooms.select("on" if self.group.isChecked() else "off")
        column.addWidget(rooms)

        line = QFrame(panel)
        line.setFixedHeight(1)
        line.setStyleSheet(f"background:{tokens.border};")
        column.addSpacing(4)
        column.addWidget(line)
        foot = QHBoxLayout()
        self.filter_result = QLabel("", panel)
        self.filter_result.setProperty("role", "hint")
        self.filter_result.setTextFormat(Qt.TextFormat.RichText)
        foot.addWidget(self.filter_result, 1)
        reset = QPushButton("↻ " + tr("重置"), panel)
        reset.setProperty("kind", "link")
        reset.setCursor(Qt.CursorShape.PointingHandCursor)
        reset.clicked.connect(self._reset_filters)
        foot.addWidget(reset)
        column.addLayout(foot)
        for signal in (self.person.currentIndexChanged, self.since.currentIndexChanged,
                       self.favorite.toggled):
            signal.connect(lambda *_a: self._count_filters())
        return panel

    def _open_filters(self) -> None:
        self.filter_panel.adjustSize()
        button = self.filter_button
        left = button.width() - self.filter_panel.width()
        self.filter_panel.move(button.mapToGlobal(QPoint(left, button.height() + 4)))
        self.filter_panel.show()

    def _count_filters(self) -> None:
        """图标右上角显示开了几项筛选（归类不算筛选）。"""
        n = sum((bool(self.person.currentData()), bool(self.since.currentData()),
                 self.favorite.isChecked()))
        tokens = current_tokens()
        badge = self.filter_badge
        badge.setText(str(n))
        badge.setStyleSheet(f"background:{tokens.accent};color:{tokens.accent_fg};"
                            "border-radius:8px;font-size:11px;font-weight:700;")
        badge.setFixedSize(max(16, 8 + 7 * len(str(n))), 16)
        badge.move(self.filter_button.width() - badge.width() + 5, -5)
        badge.setVisible(bool(n))
        badge.raise_()

    def _reset_filters(self) -> None:
        self.person.setCurrentIndex(0)
        self.since.setCurrentIndex(0)
        self.favorite.setChecked(False)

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
        if self._drawn == self._state():        # 从会话里返回、什么都没改：原样留着
            return
        self._fill_people()
        self.render_list()

    def refresh_soon(self) -> None:
        """同 `refresh`，但不让界面等：先留着上次画的，后台查好了再换掉有变化的卡片。"""
        if self._loading:
            self._again = True
            return
        store = self.hub.store
        state = self._state()
        if store is None or self._drawn == state:
            return
        self._loading, self._again = True, False
        query, limit = self._query(), self.limit

        def work() -> None:
            data: tuple | None = None
            try:
                sessions = store.sessions(**query)
                for item in sessions[:limit]:       # 一场一场来：别长时间占着库挡住记句子
                    store.add_details([item])
                data = (sessions, store.audio_bytes())
            except Exception as exc:  # noqa: BLE001 - 读不出来就留着原来的画面
                log.warning("读会话列表失败：%s", exc)
            try:
                self._loaded.emit(state, data)
            except RuntimeError:
                pass                                # 窗口已经关了

        threading.Thread(target=work, name="history-list", daemon=True).start()

    def _on_loaded(self, state: object, data: object) -> None:
        self._loading = False
        now = self._state()
        # 等的时候又记了新的句子没关系（下次再补）；换了筛选、已经画过更新的就不能用了
        if (isinstance(state, tuple) and isinstance(data, tuple) and state[1:] == now[1:]
                and (self._drawn is None or self._drawn[1:] != now[1:]
                     or self._drawn[0] < state[0])
                and QApplication.activePopupWidget() is None):
            self._fill_people()
            self.render_list(data, state)
        if self._again:
            self._again = False
            self.refresh_soon()

    def _query(self) -> dict:
        return {"person": self.person.currentData() or None,
                "since": since_ts(int(self.since.currentData() or 0)),
                "search": self.search.text(), "favorite": self.favorite.isChecked(),
                "detail": False, "hits": True}

    def _state(self) -> tuple:
        """决定列表长什么样的全部东西。"""
        store, journal, s = self.hub.store, self.hub.journal, self.hub.ctx.settings
        return (None if store is None else store.revision,
                "" if journal is None else journal.session,
                self.person.currentData(), self.since.currentData(), self.favorite.isChecked(),
                self.search.text(), self.limit, self.picking, self.hub.ctx.tokens,
                s.history_view, s.history_group_rooms, s.history_enabled, s.history_keep_days,
                s.history_max_gb, tuple(s.history_col_widths),
                time.strftime("%Y%m%d%H"))      # 「今天」「N 天后清理」随时间变

    def render_list(self, data: tuple | None = None, state: tuple | None = None) -> None:
        """`data`：后台查好的 (会话, 录音总量)，`state` 是查之前的样子；不给就当场查。"""
        self._drawn = None
        self._photos = {}
        old, self._kept = self._kept, {}
        for grid, cards in self._days:          # 卡片先拿出来：没变的原样放回去，不重做
            for card in cards:
                grid.removeWidget(card)
        clear_layout(self.list)
        self.cards, self._days, self.rows = {}, [], []
        self._grips, self._head = [], None
        store = self.hub.store
        if data is not None:
            sessions, used = data
        else:
            sessions = [] if store is None else store.sessions(**self._query())
            if store is not None:
                store.add_details(sessions[:self.limit])    # 只给摆出来的这几场算人物和时间轴
            used = 0 if store is None else store.audio_bytes()
        shown = sessions[:self.limit]
        self.hits = {item["id"] for item in shown if item.get("hits")}
        s = self.hub.ctx.settings
        self.filter_result.setText(tr("当前结果：<b>{n}</b> 个会话", n=len(sessions)))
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
        self._body.rows_mode = s.history_view == ROWS
        self._body.updateGeometry()
        if s.history_view == ROWS:
            if sessions:
                self.list.addWidget(self._table(shown))
        else:
            self._grids(shown, old)
        for sid, (_look, card) in old.items():
            if sid not in self._kept or self._kept[sid][1] is not card:
                card.hide()
                card.deleteLater()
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
        self._drawn = state or self._state()

    def _more(self) -> None:
        self.limit += PAGE_SIZE
        self.render_list()

    def _look(self, item: dict) -> tuple:
        """卡片长什么样只取决于这些；汇总有缓存，没动过的会话拿到的是同一份对象。"""
        plain = {k: v for k, v in item.items() if k not in ("voices", "sample", "_group")}
        return (plain, id(item["voices"]), item["sample"], self._tags(item),
                self._shots(item), self.hub.ctx.tokens)

    def _grids(self, sessions: list[dict],
               old: dict[str, tuple[tuple, ClickFrame]]) -> None:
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
            sid, look = item["id"], self._look(item)
            found = old.get(sid)
            if found is not None and found[0] == look:
                card = self.cards[sid] = found[1]
                self._mark(card, sid)
            else:
                card = self._card(item)
            self._kept[sid] = (look, card)
            self._voices[sid] = item["voices"]
            self._days[-1][1].append(card)

    def _fit(self) -> None:
        """按现在的宽度摆：卡片决定一行几张，列表决定收不收次要的列。"""
        self._place_cards()
        width = self._avail()
        for cells in self.rows:
            for column, need in OPTIONAL:
                cells[column].setVisible(width >= need)
        self._place_grips()

    def _place_cards(self) -> None:
        """按现在的宽度决定一行排几张，列数变了才重摆。"""
        width = self._avail() - 4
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

    def _side(self) -> int:
        return max(26, (self.width() - CONTENT_W) // 2)

    def _pad(self) -> None:
        """内容限宽居中：左右留白放在滚动区里面，滚动条才能贴着窗口边。"""
        side = self._side()
        self._column.setContentsMargins(side, 22, side, 22)

    def _avail(self) -> int:
        """内容区现在有多宽（去掉两边留白）。"""
        return self.area.viewport().width() - 2 * self._side()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._pad()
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

    def _hit(self, item: dict) -> str:
        """正在搜字：这一场里最近一处对得上的话。"""
        return snippet(item["hit"], self.search.text().strip()) if item.get("hits") else ""

    def _shots(self, item: dict) -> list[str]:
        """这一场拍了几张 VRChat 照片；没拍就是空的。"""
        photos = self._photos.get(item["id"])
        if photos is None:                      # 要去看照片文件夹：一场只看一次
            photos = self._photos[item["id"]] = len(self.hub.photos_of(item))
        return [tr("照片 {n}", n=photos)] if photos else []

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
            self.opened.emit(sid, self.search.text().strip() if sid in self.hits else "")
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
                                      tr("{n} 句", n=item["lines"]), *self._shots(item)]),
                          "dim", card, wrap=True)
        meta.setToolTip(self._details(item))
        column.addWidget(meta)

        said = self._hit(item)
        if said:
            hit = ElidedLabel(f"{tr('{n} 句', n=item['hits'])} · {said}", "hit", card)
            hit.setObjectName("SearchHit")
            hit.setToolTip(escape("\n".join(t for t in item["hit"] if t)))
            column.addWidget(hit)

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
        if self.hub.ctx.settings.history_group_rooms:
            sessions = group_by_room(sessions)
        head = QFrame(table)
        head.setProperty("role", "tablehead")
        names: list[QWidget] = []
        for text, _width in COLUMNS:
            label = QLabel(tr(text) if text else "", head)
            label.setProperty("role", "dim")
            names.append(label)
        self._line(head, names)
        column.addWidget(head)
        self._head = head
        head.installEventFilter(self)
        for index in RESIZABLE:
            self._grips.append(ColumnGrip(head, index, 1, self))
        self._grips.append(ColumnGrip(head, NAME_COL + 1, -1, self))     # 名称右边这条改的是占比列
        QTimer.singleShot(0, self, self._place_grips)
        group = ""
        for item in sessions:
            if item.get("_group") and item["_group"] != group:
                group = item["_group"]               # 换了一个房间：先放一行房间名
                title = QLabel(group, table)
                title.setProperty("role", "kicker")
                title.setContentsMargins(10, 10, 8, 4)
                column.addWidget(title)
            column.addWidget(self._row(item))
        return table

    def _line(self, frame: QFrame, cells: list[QWidget]) -> None:
        """表头和每一行按同一套列宽摆。"""
        row = QHBoxLayout(frame)
        row.setContentsMargins(8, 4, 8, 4)
        row.setSpacing(10)
        for index, (cell, (_text, base)) in enumerate(zip(cells, COLUMNS, strict=True)):
            width = self.column_width(index) if base else 0
            if width:
                cell.setFixedWidth(width)
                row.addWidget(cell, 0, Qt.AlignmentFlag.AlignVCenter)
            else:
                row.addWidget(cell, 1, Qt.AlignmentFlag.AlignVCenter)
        self.rows.append(cells)

    # ---------- 列宽 ----------
    def column_width(self, column: int) -> int:
        """这一列现在的宽度：用户拖过的，没拖过就是默认值。"""
        saved = self.hub.ctx.settings.history_col_widths
        custom = int(saved[column]) if column < len(saved) else 0
        return custom if custom > 0 else COLUMNS[column][1]

    def set_column_width(self, column: int, width: int, save: bool = True,
                         force: bool = False) -> None:
        base = COLUMNS[column][1]
        if not base:
            return
        width = max(MIN_COL_W, min(MAX_COL_W, int(width)))
        if self.rows and not force:                         # 恢复默认时不受名称列最小宽度限制
            grow = width - self.rows[0][column].width()
            name = self.rows[0][NAME_COL].width()
            if grow > 0 and name - grow < MIN_NAME_W:       # 名称列至少留这么宽
                width -= grow - max(0, name - MIN_NAME_W)
                width = max(MIN_COL_W, width)
        saved = self.hub.ctx.settings.history_col_widths
        saved.extend([0] * (len(COLUMNS) - len(saved)))
        saved[column] = width
        for cells in self.rows:
            cells[column].setFixedWidth(width)
        self._place_grips()
        if save:
            self.save_column_widths()

    def save_column_widths(self) -> None:
        self.hub.ctx.schedule_save()

    def _place_grips(self) -> None:
        """拖动条跟着表头里各列的右边缘走；被收起的列，它的拖动条也收起。"""
        head = self._head
        if head is None or not self.rows:
            return
        cells = self.rows[0]
        for grip in self._grips:
            owner = cells[grip.column if grip.sign > 0 else NAME_COL]
            grip.setVisible(not owner.isHidden())
            x = owner.geometry().right() + 5 - GRIP_W // 2
            grip.setGeometry(x, 0, GRIP_W, head.height())
            grip.raise_()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._head and event.type() in (QEvent.Type.Resize,
                                                      QEvent.Type.LayoutRequest,
                                                      QEvent.Type.Show):
            QTimer.singleShot(0, self, self._place_grips)
        return False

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
        said = self._hit(item)
        if said:                                # 搜字时这一行只放搜到的话，别的先让开
            hit = ElidedLabel(f"{tr('{n} 句', n=item['hits'])} · {said}", "hit", heading)
            hit.setObjectName("SearchHit")
            inside.addWidget(hit, 2)
        else:
            self._chips(item, inside, heading)
            for shots in self._shots(item):
                inside.addWidget(dim(shots))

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
        # 行高按内容撑开：别让整张表为了塞进窗口把每一行压矮（头像、按钮会被切掉、错位）
        inner = frame.layout()
        if inner is not None:
            frame.setMinimumHeight(inner.sizeHint().height())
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
        menu.addAction(tr("总结这场会话…")).triggered.connect(
            lambda: show_summary(self.hub, sid))
        menu.addAction(tr("复制全文")).triggered.connect(
            lambda: self.hub.copy_transcript(sid))
        menu.addAction(tr("存成文本或字幕…")).triggered.connect(
            lambda: self.hub.save_transcript(sid, self))
        menu.addAction(tr("存成网页…")).triggered.connect(lambda: show_page_card(self.hub, sid))
        menu.addAction(tr("导出这场会话…")).triggered.connect(
            lambda: self.export_requested.emit([sid]))
        menu.addAction(tr("删除这场会话")).triggered.connect(
            lambda: self.hub.delete_session(sid))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(at)
        return menu
