"""首页（控制）：状态与主按钮、实时字幕与电平、两条通道、本次会话表格。

表格保持 Tk 版的七列（时间 / 来源 / 原文 / 译文 / STT / 翻译 / chatbox）；
单击一行在表格上方展开完整内容，再单击同一行、点 ✕ 或按 Esc 收起。
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    Qt,
)
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ...export import NL, TAB, exporters, get_exporter
from ...hotkey import format_hotkey
from ...i18n import tr
from ...outputs import set_clipboard
from ...paths import history_path
from ...ui_common import (
    CHANNEL_LABELS,
    HOTKEY_DEFAULTS,
    MODE_LABELS,
    _chatbox_badge,
    _clock,
    _row_detail,
    _row_matches,
    button_label,
    status_text,
)
from .. import icons
from ..context import AppContext
from ..controllers import ensure_controllers
from ..theme import Tokens
from ..widgets.controls import ToggleSwitch
from ..widgets.indicators import LevelMeter, StatusPill
from . import Page, PageSpec

log = logging.getLogger("ui.home")

HEADLINE = "说一句话，VRChat 气泡里直接出译文"
CAPTION_IDLE = "按热键开始说话；字幕会在这里和屏幕底部同时出现"
COLLAPSE_HINT = "（单击同一行、点右上角 ✕ 或按 Esc 收起）"

#: 引擎阶段 -> (状态文案, 色调)
PHASE_LABELS = {"idle": ("就绪", "dim"), "ready": ("就绪", "ok"),
                "loading": ("加载模型…", "warn"), "recording": ("录音中", "danger"),
                "finalizing": ("翻译中…", "accent"), "error": ("出错了", "danger")}

COLUMNS = ("时间", "来源", "原文（STT/OCR）", "译文", "STT", "翻译", "chatbox")
#: (宽度, 是否拉伸, 对齐)
COLUMN_LAYOUT = ((78, False, "left"), (76, False, "center"), (300, True, "left"),
                 (300, True, "left"), (68, False, "right"), (68, False, "right"),
                 (88, False, "center"))
_ALIGN = {"left": Qt.AlignmentFlag.AlignLeft, "center": Qt.AlignmentFlag.AlignHCenter,
          "right": Qt.AlignmentFlag.AlignRight}


def row_values(item: dict) -> tuple[str, ...]:
    """一条记录在表格里的七格文字（与 Tk 版 `_insert_row` 一致）。"""
    stt = item.get("stt_ms")
    tr_ms = item.get("translate_ms")
    channel = str(item.get("channel") or "mic")
    return (
        _clock(item.get("ts")),
        tr(CHANNEL_LABELS.get(channel, "麦克风")),
        # 屏幕文字整块进来，表格一行放不下换行：显示时折成 /，展开详情里仍是原文
        (item.get("src") or "").replace("\n", " / "),
        item.get("dst") or "—",
        f"{int(stt)} ms" if stt else "—",
        f"{int(tr_ms)} ms" if tr_ms else "—",
        # 屏幕文字不走 chatbox，这一列对它没有意义
        "—" if channel != "mic" else _chatbox_badge(item.get("chatbox")),
    )


_ROOT = QModelIndex()


class SessionModel(QAbstractTableModel):
    """表格模型：`rows` 是当前显示的记录（已按搜索过滤）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.rows: list[dict] = []
        self._cells: list[tuple[str, ...]] = []

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = _ROOT) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = _ROOT) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def data(self, index: QModelIndex | QPersistentModelIndex,
             role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid():
            return None
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            text = self._cells[index.row()][index.column()]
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
        self.rows = list(rows)
        self._cells = [row_values(item) for item in self.rows]
        self.endResetModel()

    def append(self, item: dict) -> None:
        position = len(self.rows)
        self.beginInsertRows(QModelIndex(), position, position)
        self.rows.append(item)
        self._cells.append(row_values(item))
        self.endInsertRows()


def _icon_button(name: str, tip: str, parent: QWidget) -> QToolButton:
    button = QToolButton(parent)
    button.setProperty("icon_name", name)
    button.setToolTip(tip)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setAutoRaise(True)
    return button


class ChannelCard(QFrame):
    """一条通道（麦克风 / 扬声器）：图标、名字、语言对、热键与状态。"""

    def __init__(self, icon: str, title: str, parent: QWidget | None = None) -> None:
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
        text.setSpacing(3)
        self.title = QLabel(tr(title), self)
        self.title.setProperty("role", "h3")
        self.detail = QLabel("", self)
        self.detail.setProperty("role", "hint")
        self.state = QLabel("", self)
        self.state.setProperty("role", "hint")
        text.addWidget(self.title)
        text.addWidget(self.detail)
        text.addWidget(self.state)
        layout.addLayout(text, 1)
        self.right = QHBoxLayout()
        layout.addLayout(self.right)

    def set_tokens(self, tokens: Tokens) -> None:
        self.icon.setPixmap(icons.pixmap(self.icon_name, tokens.accent, 18,
                                         ratio=self.devicePixelRatioF()))


class HomePage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, scrollable=False, parent=parent)
        ensure_controllers(ctx)
        assert ctx.session is not None
        self.session = ctx.session
        self._recording_key: tuple | None = None
        self._detail_item: dict | None = None
        self._build_hero()
        self._build_caption()
        self._build_channels()
        self._build_session()

        self.session.added.connect(self._on_added)
        self.session.cleared.connect(self._on_cleared)
        self.session.caption_changed.connect(self._on_caption)
        ctx.theme_changed.connect(self._on_theme)
        assert ctx.speaker is not None
        ctx.speaker.listening_changed.connect(self._on_speaker_listening)
        if ctx.hotkeys is not None:
            ctx.hotkeys.changed.connect(self._refresh_channels)
        ctx.saved.connect(self._refresh_channels)

        self._on_theme(ctx.tokens)
        self._on_caption(*self.session.caption)
        self._refresh_channels()
        self._filter_rows()
        self.on_state(self._snapshot())

    # ---------- 抬头：标题 + 状态 + 主按钮 ----------
    def _build_hero(self) -> None:
        hero = QFrame(self)
        hero.setProperty("role", "card")
        layout = QHBoxLayout(hero)
        layout.setContentsMargins(22, 18, 22, 18)
        left = QVBoxLayout()
        left.setSpacing(10)
        headline = QLabel(tr(HEADLINE), hero)
        headline.setProperty("role", "h1")
        left.addWidget(headline)
        chips = QHBoxLayout()
        chips.setSpacing(12)
        self.pill = StatusPill(tr("就绪"), "dim", hero)
        self.hotkey_label = QLabel("", hero)
        self.hotkey_label.setProperty("role", "hint")
        chips.addWidget(self.pill)
        chips.addWidget(self.hotkey_label)
        chips.addStretch(1)
        left.addLayout(chips)
        layout.addLayout(left, 1)
        self.toggle_btn = QPushButton(button_label(self.ctx.settings.mode, False), hero)
        self.toggle_btn.setProperty("kind", "primary")
        self.toggle_btn.setProperty("size", "hero")
        self.toggle_btn.setMinimumWidth(170)
        self.toggle_btn.setFixedHeight(46)
        self.toggle_btn.clicked.connect(lambda: self.ctx.bridge.post("toggle", {}))
        layout.addWidget(self.toggle_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addWidget(hero)

    # ---------- 实时字幕 + 电平 ----------
    def _build_caption(self) -> None:
        card = QFrame(self)
        card.setProperty("role", "card")
        layout = QHBoxLayout(card)
        layout.setContentsMargins(22, 14, 22, 14)
        layout.setSpacing(18)
        self.caption = QLabel("", card)
        self.caption.setProperty("role", "caption")
        self.caption.setWordWrap(True)
        self.caption.setMinimumHeight(44)
        self.caption.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.caption, 1)
        self.meter = LevelMeter(card)
        layout.addWidget(self.meter, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addWidget(card)

    # ---------- 两条通道 ----------
    def _build_channels(self) -> None:
        row = QHBoxLayout()
        row.setSpacing(14)
        self.mic_card = ChannelCard("mic", "麦克风（我说的话）", self)
        self.speaker_card = ChannelCard("speaker", "扬声器通道", self)
        self.speaker_switch = ToggleSwitch(parent=self.speaker_card)
        self.speaker_switch.toggled.connect(self._on_speaker_switch)
        self.speaker_card.right.addWidget(self.speaker_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.mic_card, 1)
        row.addWidget(self.speaker_card, 1)
        self.body.addLayout(row)

    def _refresh_channels(self) -> None:
        s = self.ctx.settings
        hk = format_hotkey(s.hotkey or HOTKEY_DEFAULTS["hotkey"])
        self.hotkey_label.setText(tr("   热键 {hk}", hk=hk).strip())
        self.mic_card.detail.setText(f"{s.source_lang} → {s.target_lang}")
        self.mic_card.state.setText(tr(MODE_LABELS.get(s.mode, s.mode)))
        speaker_hk = format_hotkey(s.speaker_hotkey or HOTKEY_DEFAULTS["speaker_hotkey"])
        self.speaker_card.detail.setText(f"{s.speaker_source_lang} → {s.speaker_target_lang}")
        self._on_speaker_listening(bool(s.speaker_enabled), hotkey=speaker_hk)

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
        self.search.textChanged.connect(self._filter_rows)
        head.addWidget(self.search)
        history = QPushButton(tr("打开历史"), self)
        history.clicked.connect(lambda: self.ctx.open_path(history_path()))
        head.addWidget(history)
        for exporter in exporters():
            button = QPushButton(tr(exporter.button), self)
            button.clicked.connect(lambda _c=False, n=exporter.name: self._export_with(n))
            head.addWidget(button)
        self.body.addLayout(head)

        # 展开面板：单击一行时出现在表格上方，内容完整换行，列宽一个像素都不动
        self.detail_box = QFrame(self)
        self.detail_box.setProperty("role", "detail")
        detail = QHBoxLayout(self.detail_box)
        detail.setContentsMargins(4, 4, 6, 4)
        self.detail_text = QPlainTextEdit(self.detail_box)
        self.detail_text.setReadOnly(True)
        self.detail_text.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_text.setProperty("role", "detail")
        detail.addWidget(self.detail_text, 1)
        self.detail_close = _icon_button("close", tr("收起"), self.detail_box)
        self.detail_close.clicked.connect(self._hide_detail)
        detail.addWidget(self.detail_close, 0, Qt.AlignmentFlag.AlignTop)
        self.detail_box.hide()
        self.body.addWidget(self.detail_box)

        self.model = SessionModel(self)
        self.table = QTableView(self)
        self.table.setModel(self.model)
        self.table.setProperty("role", "session")
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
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
            if not stretch:
                header.resizeSection(column, width)
        self.table.clicked.connect(self._on_row_clicked)
        self.body.addWidget(self.table, 1)
        # Ctrl+C 复制选中行：只绑在表格上，在搜索框里按 Ctrl+C 还是复制文字
        copy = QShortcut(QKeySequence.StandardKey.Copy, self.table)
        copy.setContext(Qt.ShortcutContext.WidgetShortcut)
        copy.activated.connect(self._copy_selected)
        escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        escape.activated.connect(self._hide_detail)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        copy_btn = QPushButton(tr("复制选中"), self)
        copy_btn.clicked.connect(self._copy_selected)
        clear_btn = QPushButton(tr("清空"), self)
        clear_btn.setProperty("kind", "ghost")
        clear_btn.clicked.connect(self._clear)
        bottom.addWidget(copy_btn)
        bottom.addWidget(clear_btn)
        bottom.addStretch(1)
        self.table_hint = QLabel("", self)
        self.table_hint.setProperty("role", "hint")
        bottom.addWidget(self.table_hint)
        self.body.addLayout(bottom)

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
        total = len(self.session.items)
        if not total:
            self.table_hint.setText("")
        elif self._query():
            self.table_hint.setText(tr("共 {n} 条 · 显示 {m} 条", n=total,
                                       m=self.model.rowCount()))
        else:
            self.table_hint.setText(tr("共 {n} 条", n=total))

    def _on_added(self, item: dict) -> None:
        query = self._query()
        if not query or _row_matches(item, query):
            self.model.append(item)
            self.table.scrollToBottom()
            if query:
                self.search_hint.setText(tr("匹配 {n} 条", n=self.model.rowCount()))
        self._update_hint()

    def _on_cleared(self) -> None:
        self._filter_rows()

    def _clear(self) -> None:
        self.session.clear()

    # ---------- 行展开 ----------
    def _on_row_clicked(self, index: QModelIndex) -> None:
        from PySide6.QtWidgets import QApplication

        mods = QApplication.keyboardModifiers()
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return                              # 多选时不展开
        if not index.isValid() or index.row() >= len(self.model.rows):
            return
        item = self.model.rows[index.row()]
        if self._detail_item is item:
            self._hide_detail()
            return
        self._show_detail(item)

    def _show_detail(self, item: dict) -> None:
        self._detail_item = item
        self.detail_text.setPlainText(_row_detail(item, COLLAPSE_HINT))
        self.detail_box.show()
        document = self.detail_text.document()
        document.setTextWidth(max(200, self.detail_text.viewport().width()))
        lines = max(4, min(14, int(document.size().height())))
        spacing = self.detail_text.fontMetrics().lineSpacing()
        margin = int(document.documentMargin() * 2) + 12   # 文档边距 + QSS 上下 padding
        self.detail_text.setFixedHeight(lines * spacing + margin)

    def _hide_detail(self) -> None:
        self._detail_item = None
        self.detail_box.hide()

    # ---------- 复制 / 导出 ----------
    def _selected_items(self) -> list[dict]:
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        if not rows:
            current = self.table.currentIndex()
            if current.isValid():
                rows = [current.row()]
        return [self.model.rows[r] for r in rows if r < len(self.model.rows)]

    def _copy_selected(self) -> None:
        """复制选中的行：一行一句「原文<Tab>译文」，粘进聊天框就能用。"""
        items = self._selected_items()
        if not items:
            self.ctx.flash(tr("先选中一行（Ctrl+C 复制选中行）"))
            return
        content = NL.join((item.get("src") or "") + TAB + (item.get("dst") or "")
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
        phase = str(state.get("phase") or "idle")
        mode = self.ctx.settings.mode
        text, tone = PHASE_LABELS.get(phase, (phase, "dim"))
        recording = phase == "recording"
        text = tr(text)
        if recording:
            text = status_text(mode, float(state.get("recording_s") or 0.0))
        models = self.ctx.models
        if models is not None and models.loading and phase in ("idle", "ready"):
            text, tone = tr("加载模型…"), "warn"
        self.pill.set_state(text, tone)
        key = (mode, recording)
        if key != self._recording_key:
            self._recording_key = key
            self.toggle_btn.setText(button_label(mode, recording))
            self.toggle_btn.setProperty("kind", "danger" if recording else "primary")
            self.toggle_btn.style().unpolish(self.toggle_btn)
            self.toggle_btn.style().polish(self.toggle_btn)
        self.meter.set_level(float(state.get("level") or 0.0) if recording else 0.0)

    def _on_caption(self, stable: str, tentative: str) -> None:
        if not stable and not tentative:
            self.caption.setText(tr(CAPTION_IDLE))
            self.caption.setProperty("idle", True)
        else:
            self.caption.setText(stable + (f"  {tentative}" if tentative else ""))
            self.caption.setProperty("idle", False)
        self.caption.style().unpolish(self.caption)
        self.caption.style().polish(self.caption)

    def _on_theme(self, tokens: Tokens) -> None:
        self.mic_card.set_tokens(tokens)
        self.speaker_card.set_tokens(tokens)
        self.detail_close.setIcon(icons.icon("close", tokens.dim, 14))

    def on_shown(self) -> None:
        self._refresh_channels()

