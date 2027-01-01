"""气泡看板页：大号气泡预览，下面按页按行编辑。关着时这一页只有开关。"""

from __future__ import annotations

import re
import threading
import time
from functools import partial

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, Signal
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ... import board
from ...i18n import tr
from .. import icons
from ..board_ctl import BoardController
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox, lang_options
from ..history.common import icon_button
from ..widgets.chatbox import ChatboxBubble
from ..widgets.controls import Combo, DoubleSpinBox
from ..widgets.scene_bar import ask_name
from ..widgets.search_popup import SearchPopup, language_words
from ..widgets.var_colors import VariableLineEdit
from . import Page, PageSpec
from .sounds import DragHandle

PREVIEW_EVERY_S = 0.5
SLIDE_MS = 160
_BAR_NAMES = {"blocks": "█████░░░░░", "squares": "▮▮▮▮▮▯▯▯▯▯", "dots": "●●●●●○○○○○",
              "line": "━━━━━─────"}


class BoardPreview(ChatboxBubble):
    """首页那只气泡的大号版本，只看不改。"""

    box_h, box_max_w, fonts = 270, 520, (22, 20, 18, 16, 15, 14, 13, 12, 11)

    raw = 0                              # 没截断时的字数：超出 144 的部分发不出去

    def show_text(self, text: str, raw: int | None = None) -> None:
        self.raw = len(text) if raw is None else raw
        self.state.message = (text, 1, 1, "") if text else None
        self._sync()
        self.update()                    # 字数变了但屏幕上的字没变（超出的部分）也要重画

    def count_of(self, view) -> int:
        return self.raw if view.text else 0

    def _clickable(self, point) -> bool:
        return False


class LineRow(QWidget):
    def __init__(self, page: BoardPage, text: str) -> None:
        super().__init__(page.lines_box)
        self.slide = QPropertyAnimation(self, b"pos", self)     # 换顺序时滑过去
        self.slide.setDuration(SLIDE_MS)
        self.slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.grip = DragHandle(lambda _y: None, partial(page.drag, self), page.commit_lines, self)
        row.addWidget(self.grip)
        self.edit = VariableLineEdit(text, self, extra=page.plugin_keys)
        self.edit.setMaxLength(board.MAX_CHARS)
        self.edit.textChanged.connect(lambda _t: page.commit_lines())
        row.addWidget(self.edit, 1)
        self.translate = icon_button("translate", tr("翻译这一行，译文放到下一行"), self)
        self.translate.clicked.connect(lambda _c=False: page.open_translate(self))
        row.addWidget(self.translate)
        self.insert = icon_button("braces", tr("插入变量"), self)
        self.insert.clicked.connect(lambda _c=False: page.open_variables(self))
        row.addWidget(self.insert)
        self.remove = icon_button("close", tr("删除这一行"), self)
        self.remove.clicked.connect(lambda _c=False: page.remove_line(self))
        row.addWidget(self.remove)


_TOKEN = re.compile(r"(\{[a-z_]+(?::[^{}]*)?\})")
_NO_SPACE = ("zh", "zh-Hant", "ja", "th")        # 这些语言的句子之间不加空格


class BoardPage(Page):
    translated = Signal(object, str, str)        # 原来的行, 译文, 错误

    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self.controller = ctx.board or BoardController(ctx, self)
        self.page_index = 0
        self.rows: list[LineRow] = []
        self._loading = False
        self._previewed = 0.0
        self._armed = ""                      # 等第二下确认的删除：board / page
        self._icons: list[tuple[QToolButton, str]] = []
        self._build()
        self.translated.connect(self._on_translated)
        ctx.settings_changed.connect(self._on_setting)
        ctx.scene_applied.connect(self.reload)
        ctx.theme_changed.connect(self._repaint_icons)
        self._apply_visibility()

    # ---------- 搭界面 ----------
    def _button(self, icon: str, tip: str, slot, parent: QWidget) -> QToolButton:
        button = icon_button(icon, tip, parent)
        self._icons.append((button, icon))
        button.clicked.connect(lambda _c=False: slot())
        return button

    def _build(self) -> None:
        head = Card(parent=self)
        head_form = FormBuilder(self.ctx, head.grid, head)
        self.enable_switch = head_form.check("board_enabled", "启用气泡看板",
                                             on_change=lambda _v: self._toggled())
        self.body.addWidget(head)

        preview = Card(parent=self)
        form = FormBuilder(self.ctx, preview.grid, preview)
        self.preview = BoardPreview("在下面写点什么", preview)
        form.add_full(self.preview)
        self.note = form.hint("")
        self.body.addWidget(preview)

        editor = Card(parent=self)
        column = QVBoxLayout()
        column.setSpacing(10)
        editor.grid.addLayout(column, 0, 0, 1, 2)
        self.board_box = Combo(editor)
        self.board_box.setMinimumWidth(220)
        self.board_box.currentIndexChanged.connect(self._pick)
        self.delete_board_button = self._button("trash", tr("删除这套看板"),
                                                self._delete_board, editor)
        column.addLayout(hbox(
            self.board_box,
            self._button("plus", tr("新建看板"), self._new_board, editor),
            self._button("pencil", tr("改名"), self._rename_board, editor),
            self._button("copy", tr("复制一套"), self._copy_board, editor),
            self.delete_board_button,
            -1,
            self._button("import", tr("从剪贴板导入"), self._import, editor),
            self._button("export", tr("复制成文字分享"), self._export, editor)))

        self.page_label = QLabel("", editor)
        self.prev_button = self._button("left", tr("上一页"), partial(self._turn, -1), editor)
        self.next_button = self._button("right", tr("下一页"), partial(self._turn, 1), editor)
        self.add_page_button = self._button("plus", tr("加一页"), self._add_page, editor)
        self.delete_page_button = self._button("trash", tr("删除这一页"),
                                               self._delete_page, editor)
        column.addLayout(hbox(self.prev_button, self.page_label, self.next_button, -1,
                              self.add_page_button, self.delete_page_button))

        self.lines_box = QWidget(editor)
        self.lines = QVBoxLayout(self.lines_box)
        self.lines.setContentsMargins(0, 0, 0, 0)
        self.lines.setSpacing(6)
        column.addWidget(self.lines_box)
        self.add_line_button = self._button("plus", tr("加一行"), self.add_line, editor)
        column.addLayout(hbox(self.add_line_button, -1))
        self.body.addWidget(editor)

        options = Card(parent=self)
        form = FormBuilder(self.ctx, options.grid, options)
        self.seconds = DoubleSpinBox(options)
        self.seconds.setRange(3, 120)
        self.seconds.setDecimals(0)
        self.seconds.setSuffix(" " + tr("秒"))
        self.seconds.setFixedWidth(110)
        self.seconds.setKeyboardTracking(False)
        self.seconds.valueChanged.connect(lambda v: self._set_field("seconds", float(v)))
        start = form.grid.count()
        form.add_row("翻页间隔", self.seconds, stretch=False)
        self.page_seconds = DoubleSpinBox(options)
        self.page_seconds.setRange(0, 120)
        self.page_seconds.setDecimals(0)
        self.page_seconds.setSpecialValueText(tr("同翻页间隔"))
        self.page_seconds.setSuffix(" " + tr("秒"))
        self.page_seconds.setFixedWidth(130)
        self.page_seconds.setKeyboardTracking(False)
        self.page_seconds.valueChanged.connect(self._set_page_seconds)
        form.add_row("这一页停留", self.page_seconds, stretch=False)
        self._seconds_rows = form.widgets_since(start)       # 只有一页的看板不翻页，这一项藏起来
        form.check("board_keep", "说话、打字时看板也留着，译文排在它下面",
                   tip="气泡最多 144 个字：放不下时先省掉看板下面几行，译文不会少。")
        form.spin("board_resume_s", "说完话后自动恢复", 3, 600, 1, unit="秒")
        form.spin("board_refresh_s", "内容变化最快几秒刷新一次", 1, 30, 0.5, unit="秒")
        form.spin("board_keepalive_s", "内容不变时几秒重发一次", 1, 30, 0.5, unit="秒")
        self.bar_box = Combo(options)
        for key, sample in _BAR_NAMES.items():
            self.bar_box.addItem(sample, key)
        self.bar_box.currentIndexChanged.connect(
            lambda _i: self._set_field("bar", self.bar_box.currentData()))
        form.add_row("进度条样式", self.bar_box, stretch=False)
        self.divider_box = Combo(options)
        for key, sample in board.DIVIDERS.items():
            self.divider_box.addItem(sample, key)
        self.divider_box.currentIndexChanged.connect(
            lambda _i: self._set_field("divider", self.divider_box.currentData()))
        form.add_row("分隔线样式", self.divider_box, stretch=False)
        form.hint("看板上的内容周围的人都看得到。")
        self.body.addWidget(options)
        self.details = (preview, editor, options)

        # 气泡模板和插件也用歌名，所以看板关着时也留着
        music = Card(parent=self)
        form = FormBuilder(self.ctx, music.grid, music)
        form.combo("board_player", "歌名来自", [("music", "只认音乐软件"),
                                                ("any", "什么都认（包括视频和浏览器）")])
        form.hint("看视频时不会把视频名当成歌名。开着点歌插件时，只认插件里选的音乐平台。"
                  "在网页上听歌的话，改成「什么都认」。")
        self.body.addWidget(music)
        self.body.addStretch(1)

    # ---------- 状态 ----------
    def _item(self) -> dict | None:
        """每次现取：存盘时整个列表会重建，不能攥着旧的。"""
        return self.controller.current

    def _toggled(self) -> None:
        self.ensure_board()
        self.ctx.settings_changed.emit("board_enabled")
        self._apply_visibility()
        self.controller.tick()

    def _on_setting(self, key: str) -> None:
        if key in ("board_enabled", "board_current"):
            self.ensure_board()
            self._apply_visibility()

    def _apply_visibility(self) -> None:
        on = bool(self.ctx.settings.board_enabled)
        for card in self.details:
            card.setVisible(on)
        if on:
            self.ensure_board()
            self.reload()

    def ensure_board(self) -> None:
        if self.ctx.settings.board_enabled:
            self.controller.ensure_board()

    def reload(self) -> None:
        item = self._item()
        if item is None:
            return
        self._loading = True
        self.board_box.clear()
        for entry in self.ctx.settings.boards:
            self.board_box.addItem(entry["name"], entry["id"])
        self.board_box.setCurrentIndex(max(0, self.board_box.findData(item["id"])))
        self.seconds.setValue(item["seconds"])
        self.bar_box.setCurrentIndex(max(0, self.bar_box.findData(item["bar"])))
        self.divider_box.setCurrentIndex(max(0, self.divider_box.findData(item["divider"])))
        self.page_index = min(self.page_index, len(item["pages"]) - 1)
        for row in self.rows:
            self.lines.removeWidget(row)
            row.hide()
            row.deleteLater()
        self.rows = []
        for text in item["pages"][self.page_index]:
            self._append_row(text)
        self.page_seconds.setValue(board.page_time(item, self.page_index)
                                   if item["page_seconds"][self.page_index] else 0)
        self._loading = False
        self._refresh()

    def _refresh(self) -> None:
        item = self._item()
        if item is None:
            return
        pages = len(item["pages"])
        for widget in self._seconds_rows:
            widget.setVisible(pages > 1)
        self.page_label.setText(tr("第 {n} / {total} 页", n=self.page_index + 1, total=pages))
        self.prev_button.setEnabled(self.page_index > 0)
        self.next_button.setEnabled(self.page_index < pages - 1)
        self.add_page_button.setEnabled(pages < board.PAGE_LIMIT)
        self.delete_page_button.setEnabled(pages > 1)
        self.delete_board_button.setEnabled(len(self.ctx.settings.boards) > 1)
        self.add_line_button.setEnabled(len(self.rows) < board.MAX_LINES)
        self._update_preview()

    def _update_preview(self) -> None:
        item = self._item()
        if item is None:
            return
        self._previewed = time.monotonic()
        chars, lines = self.controller.usage(item, self.page_index)
        self.preview.show_text(self.controller.preview(item, self.page_index), chars)
        used = "".join(row.edit.text() for row in self.rows)
        s = self.ctx.settings
        if not s.osc_enabled:
            note = tr("OSC 已关闭：只在这里预览，不会发到 VRChat。")
        elif not s.osc_board:
            note = tr("看板气泡已在「发送与悬浮条」页关掉：只在这里预览。")
        elif not s.vrchat_roster_enabled and ("{world}" in used or "{players}" in used):
            note = tr("世界名和房间人数要先在「会话历史」的「记录设置」里打开房间名单。")
        else:
            note = ""
        warn = []
        if chars > board.MAX_CHARS:
            warn.append(tr("超出 {n} 字：VRChat 一条最多 144 字，超出的部分发不出去。",
                           n=chars - board.MAX_CHARS))
        if lines >= board.WARN_LINES:
            warn.append(tr("约 {n}/{max} 行（VRChat 最多显示 9 行，自动换行也算）",
                           n=lines, max=board.MAX_LINES)
                        + (tr("，多出来的行不会显示。") if lines > board.MAX_LINES else ""))
        note = "\n".join([*warn, note] if note else warn)
        self.note.setText(note)
        self.note.setVisible(bool(note))

    def on_state(self, state: dict) -> None:
        if (self.ctx.settings.board_enabled
                and time.monotonic() - self._previewed >= PREVIEW_EVERY_S):
            self._update_preview()

    def on_shown(self) -> None:
        self._apply_visibility()

    # ---------- 行 ----------
    def _append_row(self, text: str) -> LineRow:
        row = LineRow(self, text)
        self.rows.append(row)
        self.lines.addWidget(row)
        row.show()
        return row

    def commit_lines(self) -> None:
        item = self._item()
        if self._loading or item is None:
            return
        item["pages"][self.page_index] = [row.edit.text() for row in self.rows]
        self.ctx.schedule_save()
        self._refresh()

    def add_line(self) -> None:
        if len(self.rows) < board.MAX_LINES:
            self._append_row("").edit.setFocus()
            self.commit_lines()

    def remove_line(self, row: LineRow) -> None:
        self.rows.remove(row)
        self.lines.removeWidget(row)
        row.hide()
        row.deleteLater()
        if not self.rows:
            self._append_row("")
        self.commit_lines()

    def drag(self, row: LineRow, global_y: int) -> None:
        y = self.lines_box.mapFromGlobal(QPoint(0, global_y)).y()
        # 按格子算目标位置：别的行还在滑的时候拿它们的坐标会来回跳
        step = row.height() + self.lines.spacing()
        target = max(0, min(len(self.rows) - 1, y // step))
        old = self.rows.index(row)
        if target == old:
            return
        before = {other: other.pos() for other in self.rows}
        for other in self.rows:
            other.slide.stop()
        self.rows.insert(target, self.rows.pop(old))
        self.lines.removeWidget(row)
        self.lines.insertWidget(target, row)
        self.lines.invalidate()
        self.lines.activate()
        row.raise_()
        for other, start in before.items():
            end = other.pos()
            if end != start:
                other.move(start)
                other.slide.setStartValue(start)
                other.slide.setEndValue(end)
                other.slide.start()

    def plugin_keys(self) -> frozenset[str]:
        """插件加的看板变量名：上色时也认它们。"""
        plugins = getattr(self.ctx.engine, "plugins", None)
        if plugins is None:
            return frozenset()
        return frozenset(key for _group, items in plugins.board_groups() for key, _name in items)

    def variables_menu(self, row: LineRow) -> QMenu:
        menu = QMenu(self)
        for group, items in board.VARIABLES:
            sub = menu.addMenu(tr(group))
            for key, name in items:
                action = sub.addAction(tr(name))
                action.triggered.connect(partial(self._insert, row, key))
        engine = self.ctx.engine
        plugins = getattr(engine, "plugins", None)
        plugin_groups = plugins.board_groups() if plugins is not None else []
        if plugin_groups:                           # 装了并启用了会加看板变量的插件才有
            sub = menu.addMenu(tr("插件"))
            for group, items in plugin_groups:
                inner = sub.addMenu(tr(group))
                for key, name in items:
                    inner.addAction(tr(name)).triggered.connect(partial(self._insert, row, key))
        action = menu.addAction(tr("分隔线"))
        action.triggered.connect(partial(self._insert, row, "line"))
        return menu

    def open_variables(self, row: LineRow) -> None:
        menu = self.variables_menu(row)
        menu.exec(row.insert.mapToGlobal(QPoint(0, row.insert.height())))
        menu.deleteLater()

    # ---------- 翻译这一行 ----------
    def open_translate(self, row: LineRow) -> None:
        """点按钮 → 选语言 → 把这一行翻成那种语言，放进下面新的一行。"""
        if len(self.rows) >= board.MAX_LINES:
            self.ctx.flash(tr("已经 {n} 行了，放不下译文。", n=board.MAX_LINES))
            return
        if not row.edit.text().strip():
            return
        options = lang_options(False)
        codes = [code for code, _label in options]
        popup = SearchPopup([(label, language_words(code)) for code, label in options], row,
                            codes.index(self.ctx.settings.target_lang)
                            if self.ctx.settings.target_lang in codes else -1)
        popup.picked.connect(lambda i: self._translate_row(row, codes[i]))
        button = row.translate
        popup.open_at(button.mapToGlobal(QPoint(0, button.height() + 2)),
                      button.mapToGlobal(QPoint(0, -2)).y(), 240)

    def _translate_row(self, row: LineRow, target: str) -> None:
        engine = self.ctx.engine
        if engine is None:
            self.ctx.flash(tr("翻译引擎还没准备好。"))
            return
        text = row.edit.text()
        row.translate.setEnabled(False)

        def work() -> None:
            try:
                # 占位符（{time} 之类）原样留着，只翻它们之间的字
                parts = _TOKEN.split(text)
                out = []
                for part in parts:
                    if _TOKEN.fullmatch(part) or not part.strip():
                        out.append(part)
                        continue
                    pairs = engine.translate_text(part.strip(), target)
                    glue = "" if target in _NO_SPACE else " "
                    out.append(glue.join(str(p["dst"]).strip() for p in pairs) or part)
                self.translated.emit(row, "".join(out).strip(), "")
            except Exception as exc:  # noqa: BLE001
                self.translated.emit(row, "", str(exc)[:80] or type(exc).__name__)

        threading.Thread(target=work, name="board-translate", daemon=True).start()

    def _on_translated(self, row: LineRow, text: str, error: str) -> None:
        if row not in self.rows:                 # 等译文的时候这行被删了
            return
        row.translate.setEnabled(True)
        if error or not text:
            self.ctx.flash(tr("翻译失败：{err}", err=error or tr("没有结果")))
            return
        if len(self.rows) >= board.MAX_LINES:
            self.ctx.flash(tr("已经 {n} 行了，放不下译文。", n=board.MAX_LINES))
            return
        new = LineRow(self, text)
        at = self.rows.index(row) + 1
        self.rows.insert(at, new)
        self.lines.insertWidget(at, new)
        new.show()
        self.commit_lines()

    def _insert(self, row: LineRow, key: str, _checked: bool = False) -> None:
        row.edit.insert("{" + key + "}")
        row.edit.setFocus()
        if board.timers(["{" + key + "}"]):
            self.ctx.flash(tr("把 20m 改成要倒数的时间：45s、1h30m、1d 都行。关掉看板再打开，会从头开始数。"))  # noqa: E501

    # ---------- 页 ----------
    def _turn(self, step: int) -> None:
        self.page_index = max(0, self.page_index + step)
        self.reload()

    def _add_page(self) -> None:
        item = self._item()
        if item is None or len(item["pages"]) >= board.PAGE_LIMIT:
            return
        item["pages"].append([""])
        item["page_seconds"].append(0.0)
        self.page_index = len(item["pages"]) - 1
        self.ctx.save_now()
        self.reload()

    def _confirmed(self, what: str) -> bool:
        """删除找不回来：要连点两下。"""
        if self._armed == what:
            self._armed = ""
            return True
        self._armed = what
        self.ctx.flash(tr("再点一次删除"))
        return False

    def _delete_page(self) -> None:
        item = self._item()
        if item is None or len(item["pages"]) <= 1:
            return
        if not self._confirmed(f"page:{item['id']}:{self.page_index}"):
            return
        del item["pages"][self.page_index]
        del item["page_seconds"][self.page_index]
        self.page_index = max(0, self.page_index - 1)
        self.ctx.save_now()
        self.reload()

    # ---------- 看板 ----------
    def _set_field(self, key: str, value: object) -> None:
        item = self._item()
        if self._loading or item is None:
            return
        item[key] = value
        self.ctx.schedule_save()
        self._update_preview()

    def _set_page_seconds(self, value: float) -> None:
        item = self._item()
        if self._loading or item is None:
            return
        item["page_seconds"][self.page_index] = float(value) if value >= 3 else 0.0
        self.ctx.schedule_save()

    def _use(self, ident: str) -> None:
        self.ctx.settings.board_current = ident
        self.page_index = 0
        self.ctx.save_now()
        self.reload()
        self.controller.tick()

    def _pick(self, index: int) -> None:
        if not self._loading and index >= 0:
            self._use(self.board_box.itemData(index))

    def _add_board(self, item: dict) -> None:
        s = self.ctx.settings
        if len(s.boards) >= board.LIMIT:
            self.ctx.flash(tr("最多存 {n} 套看板", n=board.LIMIT))
            return
        s.boards = [*s.boards, item]
        self._use(item["id"])

    def _new_board(self) -> None:
        ask_name(self.ctx, tr("新建看板"), tr("看板 {n}", n=len(self.ctx.settings.boards) + 1),
                 lambda text: "" if text.strip() else tr("先起个名字"),
                 lambda text: self._add_board(board.create(text)))

    def _rename_board(self) -> None:
        item = self._item()
        if item is None:
            return
        ask_name(self.ctx, tr("改名"), item["name"],
                 lambda text: "" if text.strip() else tr("先起个名字"), self.rename_to)

    def rename_to(self, name: str) -> None:
        item = self._item()
        if item is not None and name.strip():
            item["name"] = name.strip()[:board.NAME_MAX]
            self.ctx.save_now()
            self.reload()

    def _copy_board(self) -> None:
        item = self._item()
        if item is None:
            return
        twin = board.import_text(board.export_text(item))
        if twin is not None:
            twin["name"] = (item["name"] + " 2")[:board.NAME_MAX]
            self._add_board(twin)

    def _delete_board(self) -> None:
        s = self.ctx.settings
        item = self._item()
        if item is None or len(s.boards) <= 1 or not self._confirmed(f"board:{item['id']}"):
            return
        s.boards = [entry for entry in s.boards if entry["id"] != item["id"]]
        self._use(s.boards[0]["id"])

    def _import(self) -> None:
        item = board.import_text(QApplication.clipboard().text())
        if item is None:
            self.ctx.flash(tr("剪贴板里不是看板内容"))
            return
        self._add_board(item)

    def _export(self) -> None:
        item = self._item()
        if item is not None:
            QApplication.clipboard().setText(board.export_text(item))
            self.ctx.flash(tr("已复制，发给朋友后让他点「从剪贴板导入」"))

    def _repaint_icons(self, tokens) -> None:
        buttons = [*self._icons]
        for row in self.rows:
            buttons += [(row.insert, "braces"), (row.remove, "close")]
        for button, name in buttons:
            button.setIcon(icons.icon(name, tokens.dim, 16, 1.8))
