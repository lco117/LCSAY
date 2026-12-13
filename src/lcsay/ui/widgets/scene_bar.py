"""首页的场景条：一排场景按钮，点一下整套设置换过去；改过设置时多出「更新」「还原」。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...scenes import LIMIT, NAME_MAX
from ..context import AppContext
from ..history.common import icon_button
from .controls import HelpDot

NAME_PX = 150          # 按钮上的名字最多这么宽，再长就省略
SPACING = 6


def ask_name(ctx: AppContext, title: str, initial: str, problem: Callable[[str], str],
             done: Callable[[str], object]) -> None:
    """浮层里问一个名字。`problem(名字)` 返回不能用的原因，能用就返回空串。"""
    host = ctx.host
    if host is None:
        return
    box: dict[str, QLineEdit] = {}
    note: dict[str, QLabel] = {}

    def finish() -> None:
        text = box["edit"].text().strip()
        why = problem(text)
        if why:
            note["why"].setText(why)
            return
        host.close_card()
        done(text)

    def build(card: QFrame, column: QVBoxLayout) -> None:
        head = QLabel(title, card)
        head.setProperty("role", "h2")
        column.addWidget(head)
        edit = box["edit"] = QLineEdit(initial, card)
        edit.setMaxLength(NAME_MAX)
        edit.setPlaceholderText(tr("比如：和日本朋友聊天"))
        column.addWidget(edit)
        why = note["why"] = QLabel("", card)
        why.setProperty("role", "danger")
        column.addWidget(why)
        edit.textChanged.connect(lambda _t: why.setText(""))
        row = QHBoxLayout()
        row.addStretch(1)
        save = QPushButton(tr("保存"), card)
        save.setProperty("kind", "primary")
        save.clicked.connect(lambda _c=False: finish())
        cancel = QPushButton(tr("取消"), card)
        cancel.setProperty("kind", "ghost")
        cancel.clicked.connect(lambda _c=False: host.close_card())
        row.addWidget(save)
        row.addWidget(cancel)
        column.addLayout(row)

    host.show_card(build, width=420, escape=host.close_card, enter=finish)
    edit = box["edit"]
    edit.selectAll()
    QTimer.singleShot(0, edit, edit.setFocus)      # 浮层弹出时会先把焦点拿走


class SceneBar(QWidget):
    """始终只占一行：放不下的场景收进「更多」。"""

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        assert ctx.scenes is not None
        self.ctx, self.scenes = ctx, ctx.scenes
        # 场景再多也不能把窗口撑宽
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SPACING)
        self.title = QLabel(tr("场景"), self)
        self.title.setProperty("role", "hint")
        row.addWidget(self.title)
        self.chips: dict[str, QPushButton] = {}
        self._chip_row = QHBoxLayout()
        self._chip_row.setSpacing(SPACING)
        row.addLayout(self._chip_row)
        self.more = self._button("", self._open_more)
        self.update_btn = self._button(tr("更新"), self.scenes.update)
        self.update_btn.setToolTip(tr("把现在的设置存进这个场景"))
        self.revert_btn = self._button(tr("还原"), self.scenes.revert)
        self.revert_btn.setToolTip(tr("丢掉改动，回到这个场景存的设置"))
        for button in (self.update_btn, self.revert_btn):    # 写成文字，别和场景按钮混在一起
            button.setProperty("kind", "link")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.ensurePolished()
            button.setMinimumWidth(button.sizeHint().width() + 10)   # 意思正相反，隔开点防误点
        self.add_btn = self._button("", self.ask_new)
        self.manage = icon_button("more", tr("改名、排序、删除"), self)
        self.manage.clicked.connect(
            lambda _c=False: self._open_menu(ctx.settings.scene_current, self.manage))
        self.help = HelpDot(
            "一个场景记住一整套设置，换个聊天对象时点一下就全换过去。记住的有：语言、译文格式和风格、"
            "发不发气泡、朗读、扬声器通道开关、注音、规则、剪贴板。设备、密钥、热键、外观和热词表"
            "所有场景共用。改了设置不会自动存进场景，点「更新」才存；没更新就切走，改动会丢弃。",
            self)
        self._tail = (self.more, self.update_btn, self.revert_btn, self.add_btn, self.manage,
                      self.help)
        for widget in self._tail:
            row.addWidget(widget)
        row.addStretch(1)
        self.scenes.changed.connect(self.reload)
        self.reload()

    def _button(self, text: str, run: Callable[[], object]) -> QPushButton:
        button = QPushButton(text, self)
        button.setProperty("kind", "chip")
        button.clicked.connect(lambda _c=False: run())
        return button

    # ---------- 显示 ----------
    def reload(self) -> None:
        for chip in self.chips.values():
            chip.hide()
            self._chip_row.removeWidget(chip)
            chip.deleteLater()
        self.chips = {}
        current, modified = self.ctx.settings.scene_current, self.scenes.modified
        for item in self.scenes.items:
            chip = self._chip(item, item["id"] == current, modified)
            self._chip_row.addWidget(chip)
            self.chips[item["id"]] = chip
        some = bool(self.chips)
        self.title.setVisible(some)
        self.update_btn.setVisible(modified)
        self.revert_btn.setVisible(modified)
        self.manage.setVisible(self.scenes.current is not None)
        self.add_btn.setText("＋" if some else tr("＋ 把当前设置存为场景"))
        self.add_btn.setToolTip(tr("把当前设置存为新场景") if some else "")
        self.add_btn.setAccessibleName(tr("把当前设置存为新场景"))
        self.add_btn.setEnabled(len(self.chips) < LIMIT)
        self._fit()

    def _chip(self, item: dict, current: bool, modified: bool) -> QPushButton:
        ident = item["id"]
        chip = self._button("", lambda: self._pick(ident))
        chip.ensurePolished()                      # 字号来自样式表，先套上再量宽度
        name = QFontMetrics(chip.font()).elidedText(
            item["name"], Qt.TextElideMode.ElideRight, NAME_PX).replace("&", "&&")
        chip.setText(tr("{name} · 已改动", name=name) if current and modified else name)
        chip.setToolTip(item["name"])
        chip.setCheckable(True)
        chip.setChecked(current)
        chip.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        chip.customContextMenuRequested.connect(
            lambda pos, i=ident, c=chip: self._open_menu(i, c, pos))
        return chip

    def _pick(self, ident: str) -> None:
        if ident == self.ctx.settings.scene_current:     # 点正在用的：不动，还原有单独的按钮
            self.chips[ident].setChecked(True)
            return
        self.scenes.switch(ident)

    def _fit(self) -> None:
        """从左往右放，放不下的藏进「更多」；正在用的那个一定看得见。"""
        shown = [w for w in (self.title, *self._tail) if w is not self.more and not w.isHidden()]
        room = self.width() - sum(max(w.sizeHint().width(), w.minimumWidth()) + SPACING
                                  for w in shown)
        widths = {i: chip.sizeHint().width() + SPACING for i, chip in self.chips.items()}
        hidden: list[str] = []
        if sum(widths.values()) > room:
            self.more.setText(tr("更多 ▾"))
            room -= self.more.sizeHint().width() + SPACING
            current = self.ctx.settings.scene_current
            room -= widths.get(current, 0)
            for ident, width in widths.items():
                if ident == current:
                    continue
                if hidden or width > room:
                    hidden.append(ident)
                else:
                    room -= width
        for ident, chip in self.chips.items():
            chip.setVisible(ident not in hidden)
        self.more.setVisible(bool(hidden))
        self._hidden = hidden

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    # ---------- 菜单 ----------
    def _popup(self, menu: QMenu, anchor: QWidget, pos: QPoint | None = None) -> None:
        menu.aboutToHide.connect(menu.deleteLater)       # 不用 exec()：VR 里会停住画面
        menu.popup(anchor.mapToGlobal(pos or anchor.rect().bottomLeft()))

    def _open_more(self) -> None:
        menu = QMenu(self)
        for item in self.scenes.items:
            if item["id"] in self._hidden:
                menu.addAction(item["name"].replace("&", "&&")).triggered.connect(
                    lambda _c=False, i=item["id"]: self.scenes.switch(i))
        self._popup(menu, self.more)

    def build_menu(self, ident: str) -> QMenu:
        ids = [item["id"] for item in self.scenes.items]
        at = ids.index(ident)
        menu = QMenu(self)
        for label, run, enabled in (
                (tr("重命名"), lambda: self.ask_rename(ident), True),
                (tr("往左移"), lambda: self.scenes.move(ident, -1), at > 0),
                (tr("往右移"), lambda: self.scenes.move(ident, 1), at < len(ids) - 1),
                (tr("删除"), lambda: self.ask_delete(ident), True)):
            action = menu.addAction(label)
            action.setEnabled(enabled)
            action.triggered.connect(lambda _c=False, r=run: r())
        return menu

    def _open_menu(self, ident: str, anchor: QWidget, pos: QPoint | None = None) -> None:
        if any(item["id"] == ident for item in self.scenes.items):
            self._popup(self.build_menu(ident), anchor, pos)

    # ---------- 新建 / 改名 / 删除 ----------
    def ask_new(self) -> None:
        ask_name(self.ctx, tr("把当前设置存为场景"), self.scenes.suggested_name(),
                 self.scenes.name_problem, self.scenes.save_as)

    def _name(self, ident: str) -> str:
        return next((i["name"] for i in self.scenes.items if i["id"] == ident), "")

    def ask_rename(self, ident: str) -> None:
        ask_name(self.ctx, tr("重命名场景"), self._name(ident),
                 lambda name: self.scenes.name_problem(name, ident),
                 lambda name: self.scenes.rename(ident, name))

    def ask_delete(self, ident: str) -> None:
        host = self.ctx.host
        if host is None:
            return

        def done(choice: object) -> None:
            if choice:
                self.scenes.delete(ident)

        host.choice(tr("删除场景「{name}」？", name=self._name(ident)),
                    "只删掉存下来的这一套，现在的设置不变。",
                    [("删除", "delete", "danger"), ("取消", None, "ghost")],
                    on_done=done, width=420)
