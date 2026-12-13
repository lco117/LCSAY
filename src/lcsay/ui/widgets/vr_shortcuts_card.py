"""VR 页的「VR 快捷键区域」卡片：几行摘要 + 打开编辑窗口（`vr_shortcuts_editor`）。"""

from __future__ import annotations

import html

from PySide6.QtWidgets import QGridLayout, QLabel, QPushButton, QWidget

from ...i18n import tr
from ...vr import shortcuts
from ..context import AppContext
from ..forms import Card, hbox
from .shortcut_row import color_of, ranks
from .vr_shortcuts_editor import VrShortcutsEditor, conflict_text, gesture_name, place_name


class VrShortcutsCard(Card):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__("VR 快捷键区域",
                         "把手柄放进某个位置、做某个动作，就触发一个功能。位置、大小和做法都能改。",
                         parent=parent)
        self.ctx = ctx
        self.editor: VrShortcutsEditor | None = None
        self.table = QGridLayout()
        self.table.setHorizontalSpacing(18)
        self.table.setVerticalSpacing(6)
        self.table.setColumnStretch(2, 1)
        self.grid.addLayout(self.table, 0, 0, 1, 2)
        self.lines: list[tuple[str, str, str]] = []
        self.warning = QLabel(self)
        self.warning.setProperty("role", "warning")
        self.warning.setWordWrap(True)
        self.grid.addWidget(self.warning, 1, 0, 1, 2)
        self.edit_button = QPushButton(tr("编辑快捷键…"), self)
        self.edit_button.clicked.connect(lambda _c=False: self.open_editor())
        self.grid.addLayout(hbox(self.edit_button, -1), 2, 0, 1, 2)
        self.reload()

    def reload(self) -> None:
        """只列启用着的；停用的报个数。"""
        items = shortcuts.resolve(self.ctx.settings)
        actions = dict(shortcuts.ACTIONS)
        numbers = ranks(items)
        self.lines = [(f"{numbers[s.id]}  {tr(actions[s.action])}", gesture_name(s), place_name(s))
                      for s in items if s.enabled]
        while self.table.count():
            entry = self.table.takeAt(0)
            widget = entry.widget() if entry is not None else None
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        for row, line in enumerate(self.lines):
            for column, text in enumerate(line):
                if column == 0:                     # 编号带上和视图里一样的颜色
                    number, name = text.split("  ", 1)
                    text = (f'<span style="color:{color_of(int(number)).name()}"><b>{number}</b>'
                            f'</span>&nbsp;&nbsp;{html.escape(name)}')
                label = QLabel(text, self)
                label.setWordWrap(column == 2)          # 前两列别被挤成两行
                if column:
                    label.setProperty("role", "hint")
                self.table.addWidget(label, row, column)
        off = len(items) - len(self.lines)
        rest = tr("另有 {n} 条停用", n=off) if off else ""
        if not self.lines:
            rest = tr("没有启用的快捷键")
        if rest:
            label = QLabel(rest, self)
            label.setProperty("role", "hint")
            self.table.addWidget(label, len(self.lines), 0, 1, 3)
        text = conflict_text(items)
        self.warning.setText(text)
        self.warning.setVisible(bool(text))

    def open_editor(self) -> VrShortcutsEditor:
        owner = self.window()
        if self.editor is not None and self.editor.hosted != bool(owner.property("mirrored")):
            self.editor.close()                 # 进出过 VR：换一种形态重开
        if self.editor is None:
            self.editor = VrShortcutsEditor(self.ctx, owner)
            self.editor.changed.connect(self.reload)
            self.editor.closed.connect(self._closed)
        self.editor.open()
        return self.editor

    def _closed(self) -> None:
        self.editor = None
        self.reload()

    def showEvent(self, event) -> None:
        self.reload()
        super().showEvent(event)
