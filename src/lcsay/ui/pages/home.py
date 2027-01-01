"""首页：状态与主按钮、实时字幕与电平、两条通道、本次会话表格。

表格固定七列（时间 / 来源 / 原文 / 译文 / STT / 翻译 / chatbox）；
单击选中一行（Ctrl+C 复制），右键复制原文 / 译文或再发一次；
双击在它下面插一行展开完整内容，再双击同一行、点 ✕ 或按 Esc 收起。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from pathlib import Path

from PySide6.QtCore import (
    QAbstractTableModel,
    QEvent,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    Qt,
    QTimer,
    Slot,
)
from PySide6.QtGui import QColor, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ...export import NL, TAB, exporters, get_exporter
from ...hotkey import format_hotkey
from ...i18n import tr
from ...outputs import set_clipboard
from ...palette import blend
from ...ui_common import (
    CHANNEL_LABELS,
    COLLAPSE_HINT,
    HOTKEY_DEFAULTS,
    MODE_LABELS,
    _chatbox_badge,
    _clock,
    _row_detail,
    _row_matches,
    button_label,
    phase_status,
)
from .. import icons, phrase_menu
from ..context import AppContext
from ..controllers import ensure_controllers
from ..dialogs.ask_card import add_line_actions
from ..forms import AutoOption, lang_options
from ..theme import Tokens, current_tokens
from ..widgets.chatbox import ChatboxBubble
from ..widgets.controls import Combo, ToggleSwitch
from ..widgets.indicators import LevelMeter, StatusPill
from ..widgets.news_strip import NewsStrip
from ..widgets.pills import ForkArrow, PillButton, PillCombo, TitleRow, TogglePill
from ..widgets.scene_bar import SceneBar
from ..widgets.search_popup import SearchCombo
from ..widgets.speaker_device import device_scan, speaker_combo
from ..widgets.stylebar import StylePanel, refresh_pill
from ..widgets.type_box import RawToggle, TypeLine
from . import Page, PageSpec

log = logging.getLogger("ui.home")

CAPTION_IDLE = "按热键开始说话；字幕会在这里和屏幕底部同时出现"


COLUMNS = ("时间", "来源", "原文（STT/OCR）", "译文", "STT", "翻译", "TTS", "chatbox")
#: (宽度, 是否拉伸, 对齐)
COLUMN_LAYOUT = ((78, False, "left"), (130, False, "center"), (300, True, "left"),
                 (300, True, "left"), (68, False, "right"), (68, False, "right"),
                 (68, False, "right"), (88, False, "center"))
SOURCE_COLUMN, STT_COLUMN, MT_COLUMN, TTS_COLUMN = 1, 4, 5, 6
TEXT_MIN_W = 190                  # 原文、译文每列至少这么宽；不够就先藏毫秒数那几列
SOURCE_NARROW = 84                # 没有说话人名字时「来源」只要这么宽，省下的给原文和译文
_ALIGN = {"left": Qt.AlignmentFlag.AlignLeft, "center": Qt.AlignmentFlag.AlignHCenter,
          "right": Qt.AlignmentFlag.AlignRight}


def columns_to_hide(room: int, widths: Mapping[int, int], has_tts: bool) -> set[int]:
    """表格宽 `room` 时藏掉哪几列。`widths`：各定宽列要多宽。毫秒数双击那一行也看得到。"""
    hidden = set() if has_tts else {TTS_COLUMN}
    for column in (TTS_COLUMN, STT_COLUMN, MT_COLUMN):
        fixed = sum(width for index, width in widths.items() if index not in hidden)
        if room - fixed >= 2 * TEXT_MIN_W:
            break
        hidden.add(column)
    return hidden


def row_values(item: dict) -> tuple[str, ...]:
    """一条记录在表格里的八格文字。"""
    stt = item.get("stt_ms")
    tr_ms = item.get("translate_ms")
    tts_ms = item.get("tts_ms")
    channel = str(item.get("channel") or "mic")
    source = tr(CHANNEL_LABELS.get(channel, "麦克风"))
    if item.get("speaker"):
        source = f"{source} · {item['speaker']}"
    return (
        _clock(item.get("ts")),
        source,
        # 屏幕文字整块进来，表格一行放不下换行：显示时折成 /，展开详情里仍是原文
        (item.get("src") or "").replace("\n", " / "),
        (item.get("dst") or "—").replace("\n", " / "),     # 双语的两行
        f"{int(stt)} ms" if stt else "—",
        f"{int(tr_ms)} ms" if tr_ms else "—",
        f"{int(tts_ms)} ms" if tts_ms else "",           # 没朗读的行这格留空
        # 屏幕文字不走 chatbox，这一列对它没有意义
        "—" if channel != "mic" else _chatbox_badge(item.get("chatbox")),
    )


_ROOT = QModelIndex()


class SessionModel(QAbstractTableModel):
    """表格模型：`rows` 是当前显示的记录（已按搜索过滤）。

    展开某条记录时，它下面多出一个「详情行」：视图行号与记录下标从那里起差一，
    换算一律走 `item_index()`。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.rows: list[dict] = []
        self._cells: list[tuple[str, ...]] = []
        self.expanded: int | None = None        # 展开着的记录下标

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = _ROOT) -> int:
        if parent.isValid():
            return 0
        return len(self.rows) + (self.expanded is not None)

    def item_index(self, row: int) -> int | None:
        """视图行号 → `rows` 下标；详情行与越界返回 None。"""
        if self.expanded is not None and row > self.expanded:
            if row == self.expanded + 1:
                return None
            row -= 1
        return row if 0 <= row < len(self.rows) else None

    def expand(self, index: int) -> int:
        """在第 `index` 条记录下面插详情行，返回它的视图行号。"""
        self.collapse()
        self.beginInsertRows(QModelIndex(), index + 1, index + 1)
        self.expanded = index
        self.endInsertRows()
        return index + 1

    def collapse(self) -> None:
        if self.expanded is None:
            return
        row = self.expanded + 1
        self.beginRemoveRows(QModelIndex(), row, row)
        self.expanded = None
        self.endRemoveRows()

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        if index.isValid() and self.item_index(index.row()) is None:
            return Qt.ItemFlag.ItemIsEnabled    # 详情行不参与选中
        return super().flags(index)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = _ROOT) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def data(self, index: QModelIndex | QPersistentModelIndex,
             role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid():
            return None
        row = self.item_index(index.row())
        if row is None:
            return None
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            text = self._cells[row][index.column()]
            if role == Qt.ItemDataRole.ToolTipRole:
                return text if index.column() in (2, 3) and len(text) > 30 else None
            return text
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return _ALIGN[COLUMN_LAYOUT[index.column()][2]] | Qt.AlignmentFlag.AlignVCenter
        return None

    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return tr(COLUMNS[section])
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.TextAlignmentRole:
            return _ALIGN[COLUMN_LAYOUT[section][2]] | Qt.AlignmentFlag.AlignVCenter
        return None

    def set_rows(self, rows: list[dict]) -> None:
        self.beginResetModel()
        self.expanded = None
        self.rows = list(rows)
        self._cells = [row_values(item) for item in self.rows]
        self.endResetModel()

    def refresh_item(self, item: dict) -> None:
        for index, row in enumerate(self.rows):
            if row is item:
                self._cells[index] = row_values(item)
                view = index + (self.expanded is not None and index > self.expanded)
                self.dataChanged.emit(self.index(view, 0), self.index(view, len(COLUMNS) - 1))
                return

    def append(self, item: dict) -> None:
        position = self.rowCount()
        self.beginInsertRows(QModelIndex(), position, position)
        self.rows.append(item)
        self._cells.append(row_values(item))
        self.endInsertRows()


class _RowDelegate(QStyledItemDelegate):
    """选中 / 展开的行只是整行亮一点。

    系统样式会给每个选中的格子各画一道强调色竖线，所以底色在这里自己铺，
    选中、焦点、悬停这几个状态不交给样式画。
    """

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex | QPersistentModelIndex) -> None:
        model = index.model()
        assert isinstance(model, SessionModel)
        t = current_tokens()
        row = model.item_index(index.row())
        plain = QStyleOptionViewItem(option)
        state = QStyle.StateFlag
        selected = bool(option.state & state.State_Selected)
        plain.state &= ~(state.State_Selected | state.State_HasFocus | state.State_MouseOver)
        color = t.surface if row is None or row % 2 == 0 else t.alt
        if row is not None and (selected or row == model.expanded):
            color = blend(color, t.text, 0.09)
        painter.fillRect(option.rect, QColor(color))
        super().paint(painter, plain, index)


class _DetailPanel(QWidget):
    """详情行里的内容：只读文本（可选中复制）+ 右上角关闭。"""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 2, 8, 8)
        self.box = QFrame(self)
        self.box.setProperty("role", "detail")
        outer.addWidget(self.box)
        row = QHBoxLayout(self.box)
        row.setContentsMargins(4, 4, 6, 4)
        self.text = QPlainTextEdit(self.box)
        self.text.setReadOnly(True)
        self.text.setFrameShape(QFrame.Shape.NoFrame)
        self.text.setProperty("role", "detail")
        self.text.setPlainText(text)
        row.addWidget(self.text, 1)
        self.close_button = _icon_button("close", self.box)
        row.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignTop)

    def height_for(self, width: int, limit: int) -> int:
        """给定行宽时需要多高（4~10 行，且不超过 `limit`）。"""
        self.text.ensurePolished()
        document = self.text.document().clone(self)
        # 左右边距、关闭按钮和文本框内边距一共占掉约 80 px
        document.setTextWidth(max(200, width - 80))
        metrics = self.text.fontMetrics()
        lines = document.documentLayout().documentSize().height()
        if lines < 1 or lines > 200:            # 纯文本布局按行数给，富文本布局按像素给
            lines = document.size().height() / metrics.lineSpacing()
        document.deleteLater()
        count = max(4, min(10, round(lines)))
        return min(limit, count * metrics.lineSpacing() + 36)


def _icon_button(name: str, parent: QWidget) -> QToolButton:
    button = QToolButton(parent)
    button.setProperty("icon_name", name)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setAutoRaise(True)
    return button


LANG_COMBO_MIN_W = 84
STATUS_MIN_W = 150                 # 气泡卡片左下角的状态至少留这么宽
CLEAR_SIZE = 24                   # 气泡卡片右上角的清空按钮
TABLE_MIN_H = 200                 # 会话表格最少这么高；窗口再矮就整页滚动
TEXT_GAP = 8                      # 通道卡里各行的间距
QWIDGETSIZE_MAX = 16777215


def _from_mic(item: dict) -> bool:
    return str(item.get("channel") or "mic") == "mic"


def _fill(combo: Combo, options: list[tuple[str, str]]) -> None:
    for value, label in options:
        combo.addItem(label, value)


def _select(combo: Combo, value: str) -> None:
    combo.blockSignals(True)
    combo.setCurrentIndex(max(0, combo.findData(value)))
    combo.blockSignals(False)


def _set_tight(box: Combo, tight: bool) -> None:
    """样式表按属性去掉上下内边距，改完要重新套一遍。"""
    box.setProperty("tight", tight)
    box.style().unpolish(box)
    box.style().polish(box)


class ChannelCard(QFrame):
    """一条通道（麦克风 / 扬声器）：图标、标题行（带胶囊和开关）、源 / 目标语言下拉、状态。"""

    def __init__(self, icon: str, title: str, pill: PillButton | PillCombo,
                 trailing: QWidget | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "card")
        self.icon_name = icon
        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(12)
        self.icon = QLabel(self)
        self.icon.setFixedSize(34, 34)
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon.setProperty("role", "chip")
        layout.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(TEXT_GAP)
        self.title = QLabel(tr(title), self)
        self.title.setProperty("role", "h3")
        self.title_row = TitleRow(self.title, pill, trailing, self)
        self.source = SearchCombo(self)
        self.target = SearchCombo(self)
        self.target2 = SearchCombo(self)
        for combo in (self.source, self.target, self.target2):
            combo.setMinimumWidth(LANG_COMBO_MIN_W)          # 两张卡并排，窄窗口也要放得下
        self.arrow = QLabel("→", self)
        self.arrow.setProperty("role", "hint")
        self.fork = ForkArrow(self)
        # 一行：源 → 目标。双语时源语言分出两支箭头，指向上下两个目标
        self.pair = QGridLayout()
        self.pair.setContentsMargins(0, 0, 0, 0)
        self.pair.setHorizontalSpacing(6)
        self.pair.setVerticalSpacing(4)
        self.pair.addWidget(self.source, 0, 0, 2, 1, Qt.AlignmentFlag.AlignVCenter)
        self.pair.addWidget(self.arrow, 0, 1, 2, 1)
        self.pair.addWidget(self.fork, 0, 2, 2, 1)
        self.pair.addWidget(self.target, 0, 3)
        self.pair.addWidget(self.target2, 1, 3)
        self.pair.setColumnStretch(0, 1)
        self.pair.setColumnStretch(3, 1)
        self.arrow.hide()
        self.fork.hide()
        self.target2.hide()
        #: 双语时两个目标框用原尺寸（卡片高一点）；页面放不下才压小
        self.roomy = False
        self.extra = 0              # 用原尺寸要多占的高度
        self.state = QLabel("", self)
        self.state.setProperty("role", "hint")
        # 下拉框和状态装在定高的盒子里：切双语时里面分几步换，外面一像素都不动
        self.pair_box = QWidget(self)
        lower = QVBoxLayout(self.pair_box)
        lower.setContentsMargins(0, 0, 0, 0)
        lower.setSpacing(TEXT_GAP)
        lower.addLayout(self.pair)
        lower.addWidget(self.state)
        text.addWidget(self.title_row)
        text.addWidget(self.pair_box)
        text.addStretch(1)                      # 另一张卡的胶囊换行时，这张内容仍靠上
        layout.addLayout(text, 1)
        self.set_second(False)

    def set_second(self, on: bool, roomy: bool | None = None) -> None:
        """切换第二个目标语言。开着时两个目标框占掉状态那一行；`roomy`（地方够）时
        两个框保持原尺寸，卡片高一点，否则压小、卡片高度不变。None = 沿用上次。"""
        if roomy is not None:
            self.roomy = roomy
        boxes = (self.source, self.target, self.target2)
        for box in boxes:
            box.setMinimumHeight(0)
            box.setMaximumHeight(QWIDGETSIZE_MAX)
            _set_tight(box, False)
        self.state.ensurePolished()
        line = max(self.state.sizeHint().height(), self.state.fontMetrics().height())
        full = self.source.sizeHint().height()
        room = full + TEXT_GAP + line                              # 单目标时两行占的高度
        self.extra = max(0, 2 * full + self.pair.verticalSpacing() - room)
        big = on and self.roomy
        self.pair_box.setFixedHeight(room + (self.extra if big else 0))  # 先定住，再换里面的东西
        self.arrow.setVisible(not on)
        self.fork.setVisible(on)
        self.target2.setVisible(on)
        self.state.setVisible(not on)
        self.source.setToolTip(self.state.text() if on else "")
        if not on:
            return
        each = full if big else (room - self.pair.verticalSpacing()) // 2
        for box in boxes:
            _set_tight(box, not big)
            box.setFixedHeight(each)
        self.fork.box_height = each
        self.fork.setFixedHeight(2 * each + self.pair.verticalSpacing())

    def set_tokens(self, tokens: Tokens) -> None:
        self.icon.setPixmap(icons.pixmap(self.icon_name, tokens.accent, 18,
                                         ratio=self.devicePixelRatioF()))


class HomePage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        ensure_controllers(ctx)
        assert ctx.session is not None
        self.session = ctx.session
        self._recording_key: bool | None = None
        self._detail_item: dict | None = None
        self.detail: _DetailPanel | None = None
        self._local_loading = False             # 本地翻译模型正在自动加载
        self.news = NewsStrip(ctx, self)
        self.body.addWidget(self.news)
        self._build_hero()
        self._build_caption()
        self.scene_bar = SceneBar(ctx, self)
        self.body.addWidget(self.scene_bar)
        self._build_channels()
        self._build_session()

        self.session.added.connect(self._on_added)
        self.session.cleared.connect(self._on_cleared)
        self.session.relabelled.connect(self._on_relabelled)
        self.session.caption_changed.connect(self._on_caption)
        ctx.theme_changed.connect(self._on_theme)
        ctx.bridge.engine_event.connect(self._on_local_model)
        assert ctx.speaker is not None
        ctx.speaker.listening_changed.connect(self._on_speaker_listening)
        if ctx.hotkeys is not None:
            ctx.hotkeys.changed.connect(self._refresh_channels)
        ctx.saved.connect(self._refresh_channels)

        self._on_theme(ctx.tokens)
        last = next((i for i in reversed(self.session.items) if _from_mic(i)), None)
        if last is not None:                      # 换界面语言会重建页面
            self._show_in_bubble(last)
        self._on_caption(*self.session.caption)
        self._refresh_channels()
        self._filter_rows()
        self.on_state(self._snapshot())

    # ---------- 抬头：状态 + 打字框 + 主按钮 ----------
    def _build_hero(self) -> None:
        hero = QFrame(self)
        hero.setProperty("role", "card")
        layout = QHBoxLayout(hero)
        layout.setContentsMargins(18, 12, 18, 12)
        layout.setSpacing(12)
        self.pill = StatusPill(tr("就绪"), "dim", hero)
        self.hotkey_label = QLabel("", hero)
        self.hotkey_label.setProperty("role", "hint")
        layout.addWidget(self.pill)
        layout.addWidget(self.hotkey_label)
        self.local_note = QLabel("", hero)
        self.local_note.setProperty("role", "hint")
        self.local_note.hide()
        layout.addWidget(self.local_note)
        self._note_timer = QTimer(self)
        self._note_timer.setSingleShot(True)
        self._note_timer.timeout.connect(self.local_note.hide)
        self.type_line = TypeLine(self.ctx, hero)    # 不想开口时打字，走同一条翻译链路
        self.type_line.setMinimumWidth(170)
        self.ctx.edit_requested.connect(self._edit_line)
        layout.addSpacing(6)
        layout.addWidget(self.type_line, 1)
        self.raw_btn = RawToggle(self.ctx, hero)
        layout.addWidget(self.raw_btn)
        self.phrase_btn = _icon_button("star", hero)
        tip = tr("常用语：存几句常说的话，点一下就翻译发出去")
        self.phrase_btn.setToolTip(tip)
        self.phrase_btn.setAccessibleName(tip)
        self.phrase_btn.clicked.connect(self._phrase_menu)
        layout.addWidget(self.phrase_btn)
        self.toggle_btn = QPushButton(button_label(False), hero)
        self.toggle_btn.setProperty("kind", "primary")
        self.toggle_btn.setProperty("size", "hero")
        self.toggle_btn.setMinimumWidth(170)
        self.toggle_btn.setFixedHeight(40)
        self.toggle_btn.clicked.connect(lambda: self.ctx.bridge.post("toggle", {}))
        layout.addWidget(self.toggle_btn)
        self.body.addWidget(hero)

    def _edit_line(self, text: str) -> None:
        """把一句话放进打字框，等用户改了再发。"""
        self.ctx.navigate.emit("home")
        self.type_line.setText(text)
        self.type_line.setFocus()

    def _phrase_menu(self) -> None:
        button = self.phrase_btn
        menu = phrase_menu.build(self.ctx, button, self.type_line.text())
        menu.popup(button.mapToGlobal(button.rect().bottomLeft()))

    # ---------- 聊天气泡 + 电平 ----------
    def _build_caption(self) -> None:
        card = self.caption_card = QFrame(self)
        card.setProperty("role", "card")
        layout = QHBoxLayout(card)
        layout.setContentsMargins(22, 8, 22, 8)
        layout.setSpacing(18)
        self.meter = LevelMeter(card)
        # 左边这一栏和右边的电平条同宽：气泡才落在卡片正中
        caption = QLabel(tr("气泡预览"), card)
        caption.setProperty("role", "hint")
        caption.setWordWrap(True)
        caption.setFixedWidth(self.meter.width())
        caption.setContentsMargins(0, 6, 0, 0)
        side = QVBoxLayout()
        side.setSpacing(0)
        side.addWidget(caption)
        side.addStretch(1)
        layout.addLayout(side)
        self.bubble = ChatboxBubble(CAPTION_IDLE, card)
        self.bubble.edit_requested.connect(self.edit_bubble)
        self.ctx.bridge.engine_event.connect(self._on_bubble_event)
        layout.addWidget(self.bubble, 1)
        # 右边一栏：顶上是清空，电平条仍在正中（底下垫一块和按钮一样高的空）
        self.clear_button = _icon_button("eraser", card)
        self.clear_button.setFixedSize(CLEAR_SIZE, CLEAR_SIZE)
        self.clear_button.setToolTip(tr("清空气泡"))
        self.clear_button.setAccessibleName(tr("清空气泡"))
        self.clear_button.clicked.connect(lambda _c=False: self.clear_bubble())
        right = QVBoxLayout()
        right.setSpacing(0)
        self.board_button = _icon_button("board", card)
        self.board_button.setFixedSize(CLEAR_SIZE, CLEAR_SIZE)
        self.board_button.setToolTip(tr("气泡看板"))
        self.board_button.setAccessibleName(tr("气泡看板"))
        self.board_button.clicked.connect(lambda _c=False: self._toggle_board())
        self._show_board_button()
        top = QHBoxLayout()
        top.setSpacing(4)
        top.addStretch(1)
        top.addWidget(self.board_button)
        top.addWidget(self.clear_button)
        right.addLayout(top)
        right.addStretch(1)
        right.addWidget(self.meter)
        right.addStretch(1)
        right.addSpacing(CLEAR_SIZE)
        layout.addLayout(right)
        # 识别中 / 翻译中：整张卡片的左下角，不占布局，字多字少都不挤气泡
        self.bubble_status = QLabel("", card)
        self.bubble_status.setProperty("role", "hint")
        self.bubble_status.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.bubble.changed.connect(self._place_status)
        self._place_status()
        self.body.addWidget(card)

    def _place_status(self) -> None:
        """写上状态，长度到气泡（或它左下角的小字）为止；窄窗口里至少留 STATUS_MIN_W。"""
        label, state = self.bubble_status, self.bubble.state
        if not state.status():
            label.clear()
            label.hide()
            return
        metrics = label.fontMetrics()
        bare = metrics.horizontalAdvance(state.status(lambda _phrase: ""))
        left = 22
        room = max(STATUS_MIN_W, int(self.bubble.x() + self.bubble.free_left()) - left - 12)
        label.setText(state.status(lambda phrase: metrics.elidedText(    # 最新的字在末尾
            phrase, Qt.TextElideMode.ElideLeft, max(0, room - bare))))
        label.adjustSize()
        label.move(left, self.caption_card.height() - label.height() - 8)
        label.show()
        label.raise_()

    def _toggle_board(self) -> None:
        if self.ctx.board is not None:
            self.ctx.board.set_enabled(not self.ctx.settings.board_enabled)
        self._show_board_button()

    def _show_board_button(self) -> None:
        """开着时图标换成主题色。"""
        on = bool(self.ctx.settings.board_enabled)
        tokens = current_tokens()
        self.board_button.setIcon(icons.icon("board", tokens.accent if on else tokens.dim, 15))

    def clear_bubble(self) -> None:
        """VRChat 里的气泡和这里的预览一起清掉。"""
        self.ctx.bridge.post("clear_chatbox", {})

    # ---------- 手动修正气泡 ----------
    def edit_bubble(self) -> None:
        """把气泡里发出去的那条变成输入框；改的内容持续刷到 chatbox。"""
        engine = self.ctx.engine
        if self.bubble.editor is not None:
            self.bubble.editor.setFocus()
            return
        editor = self.bubble.edit()
        if editor is None or engine is None:
            self.bubble.end_edit()
            self.ctx.flash(tr("气泡里还没有可以修正的内容"))
            return
        engine.begin_bubble_edit(editor.toPlainText())
        editor.textChanged.connect(lambda: engine.update_bubble_edit(editor.toPlainText()))
        editor.committed.connect(self._commit_bubble)
        editor.cancelled.connect(self._cancel_bubble)
        self.ctx.flash(tr("正在修正气泡：回车或点别处保存，Esc 还原；新的译文先排队"))

    def _commit_bubble(self, text: str) -> None:
        if self.ctx.engine is not None:
            self.ctx.engine.end_bubble_edit(text)
        fresh = self.bubble.state.message is None
        self.bubble.end_edit(text)
        off = self._bubble_off_note()
        if text and fresh and off:                # 别让人以为发出去了
            self.bubble.show_sent(text, note=off)

    def _bubble_off_note(self) -> str:
        """我说的话现在不进 VRChat 气泡时，首页气泡上写的那句；进气泡时是空串。"""
        s = self.ctx.settings
        if not s.osc_enabled:
            return tr("OSC 已关闭 · 预览")
        return "" if s.osc_translation else tr("翻译气泡已关闭 · 预览")

    def _cancel_bubble(self) -> None:
        if self.ctx.engine is not None:
            self.ctx.engine.end_bubble_edit(None)
        self.bubble.end_edit()

    def _on_bubble_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name == "chatbox_live":                # 边说边翻：VRChat 上换成了这串字
            self.bubble.set_box(str(data.get("text") or ""))
        elif name == "chatbox_page":              # 发出去一页就换一页，长句从第 1 页看起
            self.bubble.show_page(str(data.get("text") or ""), int(data.get("page") or 1),
                                  int(data.get("pages") or 1),
                                  tuple(data.get("sources") or ()))
        elif name in ("clear_chatbox", "board_cleared"):   # 首页按钮、VR 快捷键、关掉看板
            self.bubble.end_edit()
            self.bubble.reset()
        elif name == "bubble_edit_done" and data.get("timed_out"):
            self.bubble.end_edit(str(data.get("text") or ""))
            self.ctx.flash(tr("一分钟没动，已按当前内容结束修正"))

    def _show_in_bubble(self, item: dict) -> None:
        """一句麦克风的话有结果了：气泡里放对方实际看到的那条。"""
        src, dst = str(item.get("src") or ""), str(item.get("dst") or "")
        boxes = [b for b in item.get("chatbox") or []
                 if isinstance(b, dict) and b.get("args")]
        if boxes:                                 # 翻页时屏幕上停着的是最后一页
            self.bubble.show_sent(str(boxes[-1]["args"][0]), src, pages=len(boxes))
            return
        if item.get("untranslated"):
            self.bubble.show_sent(src, src, note=tr("翻译失败，只有原文"))
            return
        engine = self.ctx.engine
        preview = engine.preview_messages([(dst, src)]) if engine is not None else []
        note = self._bubble_off_note() or tr("没有发到 chatbox")
        self.bubble.show_sent(preview[-1] if preview else dst, src, pages=len(preview), note=note)

    # ---------- 两条通道 ----------
    def _build_channels(self) -> None:
        row = QHBoxLayout()
        row.setSpacing(14)
        self.style_pill = PillButton(tr("风格"), self)
        self.second_pill = TogglePill(tr("双语"), "2", self)
        self.second_pill.setAccessibleName(tr("气泡同时发第二种语言"))
        self.second_pill.setToolTip(tr("气泡同时发第二种语言"))
        self.second_pill.toggled.connect(self._on_second_toggled)
        self.mic_card = ChannelCard("mic", "麦克风（我说的话）", self.style_pill,
                                    self.second_pill, parent=self)
        self.speaker_switch = ToggleSwitch(parent=self)
        self.speaker_switch.setAccessibleName(tr("扬声器通道（别人说的话）"))
        self.speaker_switch.toggled.connect(self._on_speaker_switch)
        self.device_combo = PillCombo(tr("设备"), tr("自动"), self)
        speaker_combo(self.ctx, self, self.device_combo)
        device_scan(self.ctx).changed.connect(self._on_devices)
        self.speaker_card = ChannelCard("speaker", "扬声器通道（别人说的话）", self.device_combo,
                                        self.speaker_switch, self)
        self.device_combo.currentIndexChanged.connect(
            lambda _i: self.speaker_card.title_row.relayout())
        self.ctx.settings_changed.connect(self._on_setting)
        for card, prefix in ((self.mic_card, ""), (self.speaker_card, "speaker_")):
            for combo, side in ((card.source, "source"), (card.target, "target")):
                key = f"{prefix}{side}_lang"
                auto = key in ("source_lang", "speaker_source_lang")
                _fill(combo, lang_options(auto, with_code=False))
                combo.currentIndexChanged.connect(
                    lambda i, c=combo, k=key: self._on_choice(k, c.itemData(i)))
                if auto:
                    AutoOption(self.ctx, combo, key, tr("自动"))
        _fill(self.mic_card.target2, lang_options(False, with_code=False))
        self.mic_card.target2.currentIndexChanged.connect(
            lambda i: self._on_choice("second_target_lang", self.mic_card.target2.itemData(i)))
        self.style_panel = StylePanel(self.ctx.settings, self.style_pill, self)
        self.style_pill.clicked.connect(self.style_panel.toggle)
        self.style_panel.changed.connect(self._on_style_changed)
        row.addWidget(self.mic_card, 1)
        row.addWidget(self.speaker_card, 1)
        self.body.addLayout(row)

    @Slot()
    def _on_devices(self) -> None:
        self.speaker_card.title_row.relayout()             # 设备名长短变了

    def _on_setting(self, key: str) -> None:
        if key == "board_enabled":
            self._show_board_button()
        if key in ("target_lang", "second_target_lang"):    # 跟着对方换的，不等存盘就显示出来
            self._refresh_channels()
        if key == "speaker_device_name":                    # 扬声器通道页换了设备
            self.speaker_card.title_row.relayout()

    def _refresh_channels(self) -> None:
        s = self.ctx.settings
        hk = format_hotkey(s.hotkey or HOTKEY_DEFAULTS["hotkey"])
        self.hotkey_label.setText(tr("   热键 {hk}", hk=hk).strip())
        _select(self.mic_card.source, s.source_lang)
        _select(self.mic_card.target, s.target_lang)
        _select(self.mic_card.target2, s.second_target_lang)
        self.second_pill.blockSignals(True)
        self.second_pill.setChecked(s.second_lang_enabled)
        self.second_pill.blockSignals(False)
        self.mic_card.state.setText(tr(MODE_LABELS.get(s.mode, s.mode)) if s.translate_enabled
                                    else tr("只发原文，不翻译"))
        self.mic_card.set_second(s.second_lang_enabled)
        QTimer.singleShot(0, self, self._fit_second)
        refresh_pill(self.style_pill, s)
        self.mic_card.title_row.relayout()
        self.bubble.hover_hint = tr("点击修改 · {hk}", hk=format_hotkey(
            s.edit_hotkey or HOTKEY_DEFAULTS["edit_hotkey"]))
        speaker_hk = format_hotkey(s.speaker_hotkey or HOTKEY_DEFAULTS["speaker_hotkey"])
        _select(self.speaker_card.source, s.speaker_source_lang)
        _select(self.speaker_card.target, s.speaker_target_lang)
        self._on_speaker_listening(bool(s.speaker_enabled), hotkey=speaker_hk)

    def _on_choice(self, key: str, value: object) -> None:
        """首页改语言：写回设置，其它页的表单跟着刷新；下一句起生效。"""
        if value is None or getattr(self.ctx.settings, key) == value:
            return
        setattr(self.ctx.settings, key, value)
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit(key)

    def _on_second_toggled(self, on: bool) -> None:
        s = self.ctx.settings
        if on and s.second_target_lang == s.target_lang:     # 两个一样等于没开
            s.second_target_lang = "ja" if s.target_lang == "en" else "en"
            _select(self.mic_card.target2, s.second_target_lang)
        self.mic_card.set_second(on)
        self._on_choice("second_lang_enabled", on)
        self._fit_second()

    def _on_style_changed(self) -> None:
        refresh_pill(self.style_pill, self.ctx.settings)
        self.mic_card.title_row.relayout()
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("output_style")

    def _on_speaker_listening(self, on: bool, hotkey: str | None = None) -> None:
        if hotkey is None:
            s = self.ctx.settings
            hotkey = format_hotkey(s.speaker_hotkey or HOTKEY_DEFAULTS["speaker_hotkey"])
        self.speaker_switch.blockSignals(True)
        self.speaker_switch.setChecked(bool(on))
        self.speaker_switch.blockSignals(False)
        state = tr("识别中") if on else tr("已暂停")
        self.speaker_card.state.setText(f"{state} · {tr('   热键 {hk}', hk=hotkey).strip()}")

    def _on_speaker_switch(self, on: bool) -> None:
        if self.ctx.speaker is not None:
            self.ctx.speaker.set_enabled(bool(on))

    # ---------- 本次会话 ----------
    def _build_session(self) -> None:
        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel(tr("本次会话"), self)
        title.setProperty("role", "h2")
        head.addWidget(title)
        head.addStretch(1)
        self.search_hint = QLabel("", self)
        self.search_hint.setProperty("role", "hint")
        head.addWidget(self.search_hint)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText(tr("搜索"))
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(220)
        self.search.setFocusPolicy(Qt.FocusPolicy.ClickFocus)    # 只有点它才聚焦
        self.search.textChanged.connect(self._filter_rows)
        head.addWidget(self.search)
        history = QPushButton(tr("打开历史"), self)
        history.clicked.connect(lambda: self.ctx.navigate.emit("history"))
        head.addWidget(history)
        for exporter in exporters():
            button = QPushButton(tr(exporter.button), self)
            button.setProperty("desktopOnly", True)    # 系统的另存为对话框
            button.clicked.connect(lambda _c=False, n=exporter.name: self._export_with(n))
            head.addWidget(button)
        self.body.addLayout(head)

        self.model = SessionModel(self)
        self.table = QTableView(self)
        self.table.setModel(self.model)
        self.table.setProperty("role", "live")   # 别叫 session：会话卡片的悬停描边会套上来
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setItemDelegate(_RowDelegate(self.table))
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)  # 顶上不露半行
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for column, (width, stretch, _align) in enumerate(COLUMN_LAYOUT):
            mode = QHeaderView.ResizeMode.Stretch if stretch else QHeaderView.ResizeMode.Fixed
            header.setSectionResizeMode(column, mode)
            if not stretch:                        # 表头文字比写死的列宽长就按文字来
                header.resizeSection(column, max(width, self._head_width(column)))
        self.table.doubleClicked.connect(self._on_row_double_clicked)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._row_menu)
        #: 表格空着时正中的一句话：还没说过话，或者搜不到
        self.empty_label = QLabel("", self.table.viewport())
        self.empty_label.setProperty("role", "placeholder")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.table.viewport().installEventFilter(self)
        self.table.setMinimumHeight(TABLE_MIN_H)
        self.body.addWidget(self.table, 1)
        # Ctrl+C 复制选中行：只绑在表格上，在搜索框里按 Ctrl+C 还是复制文字
        copy = QShortcut(QKeySequence.StandardKey.Copy, self.table)
        copy.setContext(Qt.ShortcutContext.WidgetShortcut)
        copy.activated.connect(self._copy_selected)
        escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        escape.activated.connect(self._hide_detail)

        self.table_hint = QLabel("", self)
        self.table_hint.setProperty("role", "hint")
        self.body.addWidget(self.table_hint, 0, Qt.AlignmentFlag.AlignRight)

    def _head_width(self, column: int) -> int:
        """表头那几个字要多宽。"""
        metrics = self.table.horizontalHeader().fontMetrics()
        return metrics.horizontalAdvance(tr(COLUMNS[column])) + 26

    def _fit_columns(self) -> None:
        """宽度先保原文和译文：没人名时「来源」收窄，没朗读过就藏 TTS，窗口窄再藏别的毫秒数。"""
        rows = self.model.rows
        header = self.table.horizontalHeader()
        widths = {column: max(width, self._head_width(column))
                  for column, (width, stretch, _align) in enumerate(COLUMN_LAYOUT) if not stretch}
        if not any(item.get("speaker") for item in rows):
            widths[SOURCE_COLUMN] = max(SOURCE_NARROW, self._head_width(SOURCE_COLUMN))
        if header.sectionSize(SOURCE_COLUMN) != widths[SOURCE_COLUMN]:
            header.resizeSection(SOURCE_COLUMN, widths[SOURCE_COLUMN])
        hidden = columns_to_hide(self.table.viewport().width(), widths,
                                 any(item.get("tts_ms") for item in rows))
        for column in (STT_COLUMN, MT_COLUMN, TTS_COLUMN):
            if self.table.isColumnHidden(column) != (column in hidden):
                self.table.setColumnHidden(column, column in hidden)

    def _show_empty(self) -> None:
        empty = not self.model.rows
        self.empty_label.setVisible(empty)
        if empty:
            self.empty_label.setText(tr("没有匹配的句子") if self._query() else
                                     tr("还没有内容：说话或打字之后，原文和译文会列在这里"))
            self.empty_label.setGeometry(self.table.viewport().rect())

    def search_box(self) -> QLineEdit | None:
        return self.search

    def _query(self) -> str:
        return self.search.text().strip().lower()

    def _filter_rows(self) -> None:
        """按搜索框重建表格。只改显示，「共 N 条」始终报真实总数。"""
        self._hide_detail()
        query = self._query()
        rows = [item for item in self.session.items if not query or _row_matches(item, query)]
        self.model.set_rows(rows)
        self.search_hint.setText(tr("匹配 {n} 条", n=len(rows)) if query else "")
        self._update_hint()

    def _update_hint(self) -> None:
        self._fit_columns()
        self._show_empty()
        total = len(self.session.items)
        if not total:
            self.table_hint.setText("")
        elif self._query():
            self.table_hint.setText(tr("共 {n} 条 · 显示 {m} 条", n=total,
                                       m=len(self.model.rows)))
        else:
            self.table_hint.setText(tr("共 {n} 条", n=total))

    def _on_added(self, item: dict) -> None:
        query = self._query()
        if not query or _row_matches(item, query):
            self.model.append(item)
            if self.detail is None:             # 正看着某一条时别把它滚走
                self.table.scrollToBottom()
            if query:
                self.search_hint.setText(tr("匹配 {n} 条", n=len(self.model.rows)))
        self._update_hint()
        if _from_mic(item):
            self._show_in_bubble(item)

    def _on_relabelled(self, item: dict) -> None:
        self.model.refresh_item(item)
        self._fit_columns()

    def _on_cleared(self) -> None:
        self._filter_rows()
        self.bubble.reset()

    # ---------- 行展开 ----------
    def _on_row_double_clicked(self, index: QModelIndex) -> None:
        from PySide6.QtWidgets import QApplication

        mods = QApplication.keyboardModifiers()
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return                              # 多选时不展开
        if not index.isValid():
            return
        row = self.model.item_index(index.row())
        if row is None:
            return
        item = self.model.rows[row]
        if self._detail_item is item:
            self._hide_detail()
            return
        self._show_detail(item)

    def _show_detail(self, item: dict) -> None:
        self._hide_detail()
        position = next(i for i, other in enumerate(self.model.rows) if other is item)
        row = self.model.expand(position)
        self._detail_item = item
        panel = _DetailPanel(_row_detail(item, COLLAPSE_HINT), self.table.viewport())
        panel.close_button.setIcon(icons.icon("close", self.ctx.tokens.dim, 14))
        panel.close_button.clicked.connect(self._hide_detail)
        self.detail = panel
        self.table.setSpan(row, 0, 1, len(COLUMNS))
        self.table.setIndexWidget(self.model.index(row, 0), panel)
        self._fit_detail()
        self.table.selectRow(position)
        QTimer.singleShot(0, self, self._reveal_detail)        # 等滚动范围按新行高算好

    def _reveal_detail(self) -> None:
        """把详情行滚进视野；放不下时优先露出被点的那一行。"""
        if self.model.expanded is None:
            return
        row = self.model.expanded
        self.table.scrollTo(self.model.index(row + 1, 0))       # 先露出详情
        if self.table.rowViewportPosition(row) < 0:             # 把被点的那行顶掉了：退回来
            top = QAbstractItemView.ScrollHint.PositionAtTop
            self.table.scrollTo(self.model.index(row, 0), top)

    def _fit_detail(self) -> None:
        if self.detail is None or self.model.expanded is None:
            return
        view = self.table.viewport()
        limit = max(110, view.height() - self.table.verticalHeader().defaultSectionSize())
        self.table.setRowHeight(self.model.expanded + 1,
                                self.detail.height_for(view.width(), limit))

    def _hide_detail(self) -> None:
        self._detail_item = None
        panel, self.detail = self.detail, None
        if panel is None:
            return
        panel.hide()
        self.table.clearSpans()
        self.model.collapse()                   # 详情行一删，Qt 连带销毁面板

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Resize and watched is self.table.viewport():
            self._fit_columns()
            self._fit_detail()
            self.empty_label.setGeometry(self.table.viewport().rect())
            QTimer.singleShot(0, self, self._fit_second)     # 等整页排完再量
        return super().eventFilter(watched, event)

    def _fit_second(self) -> None:
        """开着双语时：会话表格匀得出那十几像素，两个目标语言框就用原尺寸。"""
        card = self.mic_card
        if not self.ctx.settings.second_lang_enabled:
            return
        spare = self.table.height() - TABLE_MIN_H + (card.extra if card.roomy else 0)
        if (spare >= card.extra) != card.roomy:
            card.set_second(True, spare >= card.extra)

    # ---------- 复制 / 导出 ----------
    def _selected_items(self) -> list[dict]:
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        if not rows:
            current = self.table.currentIndex()
            if current.isValid():
                rows = [current.row()]
        found = (self.model.item_index(r) for r in rows)
        return [self.model.rows[i] for i in found if i is not None]

    def _row_menu(self, at: QPoint) -> QMenu | None:
        """右键：复制原文 / 译文 / 两者（多选就一行一句），我说的话还能再发一次。"""
        index = self.table.indexAt(at)
        row = self.model.item_index(index.row()) if index.isValid() else None
        if row is None:
            return None
        chosen = self.table.selectionModel()
        if not chosen.isRowSelected(index.row(), QModelIndex()):
            self.table.selectRow(index.row())       # 点在没选中的行上：改选这一行
        items = self._selected_items()
        count = len(items)
        menu = QMenu(self)
        for label, keys in ((tr("复制原文"), ("src",)), (tr("复制译文"), ("dst",)),
                            (tr("复制原文和译文"), ("src", "dst"))):
            lines = [NL.join(str(item.get(key) or "") for key in keys if item.get(key))
                     for item in items]
            text = NL.join(line for line in lines if line)
            action = menu.addAction(label)
            action.setEnabled(bool(text))
            action.triggered.connect(lambda _c=False, t=text: self._copy(t, count))
        item = self.model.rows[row]
        if count == 1:
            menu.addSeparator()
            if _from_mic(item) and str(item.get("src") or "").strip():
                said = str(item["src"])
                menu.addAction(tr("再发一次这句")).triggered.connect(
                    lambda _c=False: phrase_menu.say(self.ctx, said))
                menu.addAction(tr("存为常用语")).triggered.connect(
                    lambda _c=False: phrase_menu.keep(self.ctx, said))
            add_line_actions(self.ctx, menu, _from_mic(item), str(item.get("src") or ""),
                             str(item.get("dst") or ""))
            menu.addAction(tr("查看详情")).triggered.connect(
                lambda _c=False: self._show_detail(item))
        menu.aboutToHide.connect(menu.deleteLater)       # 不用 exec()：VR 里会停住画面
        menu.popup(self.table.viewport().mapToGlobal(at))
        return menu

    def _copy(self, text: str, count: int) -> None:
        if set_clipboard(text):
            self.ctx.flash(tr("已复制 {n} 行", n=count))

    def _copy_selected(self) -> None:
        """复制选中的行：一行一句「原文<Tab>译文」，粘进聊天框就能用。"""
        items = self._selected_items()
        if not items:
            self.ctx.flash(tr("先选中一行（Ctrl+C 复制选中行）"))
            return
        content = NL.join((item.get("src") or "") + TAB + (item.get("dst") or "").replace(NL, " / ")
                          for item in items)
        if set_clipboard(content):
            self.ctx.flash(tr("已复制 {n} 行（原文 / 译文）", n=len(items)))

    def _export_with(self, name: str) -> None:
        """导出当前显示的行。CSV 走 UTF-8 BOM（Excel 双击不乱码），SRT 走纯 UTF-8。"""
        exporter = get_exporter(name)
        if exporter is None:
            return
        items = list(self.model.rows)
        if not items:
            self.ctx.flash(tr("表格是空的，没有可导出的内容"))
            return
        default = f"lcsay-{time.strftime('%Y%m%d-%H%M%S')}{exporter.suffix}"
        filters = ";;".join(f"{tr(label)} ({pattern})" for label, pattern in exporter.filetypes)
        path, _ = QFileDialog.getSaveFileName(
            self, tr("导出 {kind}", kind=exporter.name.upper()), default, filters)
        if not path:
            return
        if not Path(path).suffix:
            path += exporter.suffix
        try:
            with open(path, "w", encoding=exporter.encoding, newline="") as fh:
                fh.write(exporter.render(items))
        except OSError as exc:
            log.warning("导出 %s 失败：%s", exporter.name, exc)
            self.ctx.flash(tr("导出失败：{err}", err=str(exc)))
            return
        self.ctx.flash(tr("已导出 {n} 行到 {name}", n=len(items), name=Path(path).name))

    # ---------- 状态 ----------
    def _snapshot(self) -> dict:
        engine = self.ctx.engine
        if engine is None:
            return {"phase": "idle", "recording_s": 0.0, "level": 0.0}
        try:
            return engine.state()
        except Exception:                       # noqa: BLE001
            return {"phase": "idle", "recording_s": 0.0, "level": 0.0}

    def on_state(self, state: dict) -> None:
        recording = state.get("phase") == "recording"
        loading = bool(self.ctx.models is not None and self.ctx.models.loading)
        text, tone = phase_status(state, loading)
        if self._local_loading and state.get("phase") in ("idle", "ready"):
            text, tone = tr("加载本地模型…"), "warn"
        self.pill.set_state(text, tone)
        if recording != self._recording_key:
            self._recording_key = recording
            self.toggle_btn.setText(button_label(recording))
            self.toggle_btn.setProperty("kind", "danger" if recording else "primary")
            self.toggle_btn.style().unpolish(self.toggle_btn)
            self.toggle_btn.style().polish(self.toggle_btn)
        self.meter.set_bands(state.get("spectrum") if recording else None)
        self.bubble.set_phase(str(state.get("phase") or ""))

    def _on_local_model(self, name: str, payload: object) -> None:
        if name != "local_model":
            return
        data = payload if isinstance(payload, dict) else {}
        state = str(data.get("state") or "")
        self._local_loading = state == "loading"
        self._note_timer.stop()
        if state == "loading":
            text = tr("本地翻译模型加载中，现在说的话加载完就翻")
        elif state == "ready":
            text = tr("本地翻译模型已就绪（{s} 秒）", s=data.get("seconds", 0))
            self._note_timer.start(6000)
        else:
            error = str(data.get("error") or "")
            text = tr("本地翻译模型加载失败：{err}", err=error[:60])
            self.local_note.setToolTip(error)
        self.local_note.setText(text)
        self.local_note.show()
        self.on_state(self._snapshot())

    def _on_caption(self, stable: str, tentative: str, final: bool = False) -> None:
        self.bubble.set_caption(stable, tentative, final)

    def _on_theme(self, tokens: Tokens) -> None:
        self.mic_card.set_tokens(tokens)
        self.speaker_card.set_tokens(tokens)
        self.clear_button.setIcon(icons.icon("eraser", tokens.dim, 15))
        self.phrase_btn.setIcon(icons.icon("star", tokens.dim, 16))
        self._show_board_button()
        if self.detail is not None:
            self.detail.close_button.setIcon(icons.icon("close", tokens.dim, 14))

    def on_shown(self) -> None:
        device_scan(self.ctx).request()        # 插拔过设备也跟上（后台扫，不卡切页）
        self.speaker_card.title_row.relayout()
        self._refresh_channels()

