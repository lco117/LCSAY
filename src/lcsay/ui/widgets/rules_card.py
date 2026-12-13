"""规则区：一条一块，「如果 … 包含 … 就 …」（匹配和动作见 lcsay/rules.py）。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ... import rules as rules_mod
from ...i18n import tr
from ...rules import APPEND, DST, FIXED, REPLACE, RULES_MAX, SKIP, SRC, Rule
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox
from ..history.common import icon_button
from .controls import Combo


class RuleRow(QFrame):
    def __init__(self, card: RulesCard, rule: Rule) -> None:
        super().__init__(card)
        self.setProperty("role", "row")
        grid = QGridLayout(self)
        grid.setContentsMargins(10, 8, 6, 8)
        grid.setHorizontalSpacing(8)
        grid.setColumnStretch(2, 1)

        self.where = Combo(self)
        self.where.addItem(tr("原话包含"), SRC)
        self.where.addItem(tr("译文包含"), DST)
        self.where.setCurrentIndex(self.where.findData(rule.where))
        self.needle = QLineEdit(rule.find, self)
        self.needle.setMaxLength(rules_mod.FIND_MAX)
        self.needle.setPlaceholderText(tr("要匹配的文字"))
        self.action = Combo(self)
        for label, value in ((tr("替换成"), REPLACE), (tr("末尾追加"), APPEND),
                             (tr("整句换成"), FIXED), (tr("整句不发送"), SKIP)):
            self.action.addItem(label, value)
        self.action.setCurrentIndex(self.action.findData(rule.action))
        self.value = QLineEdit(rule.text, self)
        self.value.setMaxLength(rules_mod.TEXT_MAX)
        self.drop = icon_button("trash", tr("删除"), self)

        grid.addWidget(QLabel(tr("如果"), self), 0, 0)
        grid.addWidget(self.where, 0, 1)
        grid.addWidget(self.needle, 0, 2)
        grid.addWidget(self.drop, 0, 3)
        grid.addWidget(QLabel(tr("就"), self), 1, 0)
        grid.addWidget(self.action, 1, 1)
        grid.addWidget(self.value, 1, 2)
        self._sync()

        self.where.currentIndexChanged.connect(lambda _i: card.save())
        self.action.currentIndexChanged.connect(lambda _i: self._sync())
        self.action.currentIndexChanged.connect(lambda _i: card.save())
        self.needle.textChanged.connect(lambda _t: card.save())
        self.value.textChanged.connect(lambda _t: card.save())
        self.drop.clicked.connect(lambda _c=False: card.remove(self))

    def _sync(self) -> None:
        action = self.action.currentData()
        self.value.setVisible(action != SKIP)
        self.value.setPlaceholderText(tr("留空就是删掉") if action == REPLACE else tr("内容"))

    def rule(self) -> Rule:
        return Rule(self.where.currentData(), self.needle.text(), self.action.currentData(),
                    self.value.text())


class RulesCard(Card):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.ctx = ctx
        form = FormBuilder(ctx, self.grid, self)
        self.switch = form.check("rules_enabled", "启用规则")
        form.hint("说到或翻出某段文字时，按你定的做。只管你自己说的话。",
                  more="按文字匹配，英文不分大小写，不经过模型。先从上到下处理看原话的规则（替换会改掉送去翻译的原话），翻译完再处理看译文的。打字发送的内容不受影响。")
        self.scene_note = QLabel("", self)        # 规则跟着场景换：免得切了场景以为规则丢了
        self.scene_note.setProperty("role", "hint")
        self.scene_note.setWordWrap(True)
        self.scene_note.setTextFormat(Qt.TextFormat.PlainText)
        form.add_full(self.scene_note)
        holder = QWidget(self)
        self.list = QVBoxLayout(holder)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(8)
        form.add_full(holder)
        self.add_btn = QPushButton(tr("添加规则"), self)
        self.add_btn.clicked.connect(lambda _c=False: self.add(Rule()))
        bottom = QWidget(self)
        bottom.setLayout(hbox(self.add_btn, -1))
        form.add_full(bottom)
        self.rows: list[RuleRow] = []
        self.reload()
        ctx.scene_applied.connect(self.reload)
        if ctx.scenes is not None:
            ctx.scenes.changed.connect(self._show_scene)
        self._show_scene()

    def reload(self) -> None:
        """按设置重排所有规则（切场景后整张表都换了）。"""
        rules = rules_mod.clean(self.ctx.settings.rules)
        if rules == [row.rule() for row in self.rows]:
            return
        for row in self.rows:
            row.hide()
            row.deleteLater()
        self.rows = []
        self.add_btn.setEnabled(True)
        for rule in rules:
            self._append(rule)

    def _show_scene(self) -> None:
        scene = self.ctx.scenes.current if self.ctx.scenes is not None else None
        self.scene_note.setVisible(scene is not None)
        if scene is not None:
            self.scene_note.setText(
                tr("每个场景各有一份规则，现在是「{name}」的。", name=scene["name"]))

    def _append(self, rule: Rule) -> RuleRow:
        row = RuleRow(self, rule)
        self.rows.append(row)
        self.list.addWidget(row)
        self.add_btn.setEnabled(len(self.rows) < RULES_MAX)
        return row

    def add(self, rule: Rule) -> RuleRow:
        row = self._append(rule)
        self.save()
        row.needle.setFocus()
        return row

    def remove(self, row: RuleRow) -> None:
        self.rows.remove(row)
        row.hide()
        row.deleteLater()
        self.add_btn.setEnabled(True)
        self.save()

    def save(self) -> None:
        self.ctx.settings.rules = rules_mod.dump(row.rule() for row in self.rows)
        self.ctx.schedule_save()
