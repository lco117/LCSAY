"""「这次更新多了什么」：几条新功能，每条能直接跳到对应的设置。"""

from __future__ import annotations

from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ...highlights import CHANGED, HIGHLIGHTS, Highlight, mark_seen
from ...hotkey import format_hotkey
from ...i18n import tr
from .. import icons
from ..context import AppContext

WIDTH = 620


def show_news(ctx: AppContext) -> None:
    host = ctx.host
    if host is None:
        return
    mark_seen(ctx.settings)
    ctx.schedule_save()
    ctx.settings_changed.emit("highlights_seen")

    def go(item: Highlight) -> None:
        host.close_card()
        ctx.show_setting.emit(item.page, tr(item.setting) if item.setting else "")

    def build(card: QFrame, column: QVBoxLayout) -> None:
        head = QLabel(tr("这次更新多了什么"), card)
        head.setProperty("role", "h2")
        column.addWidget(head)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)
        grid.setColumnStretch(1, 1)
        key = format_hotkey(ctx.settings.recall_hotkey)
        for row, item in enumerate(h for h in HIGHLIGHTS if key or "{key}" not in h.text):
            mark = QLabel(card)
            mark.setPixmap(icons.icon(item.icon, ctx.tokens.accent, 20, 1.8).pixmap(20, 20))
            grid.addWidget(mark, row, 0, Qt.AlignmentFlag.AlignTop)
            words = QVBoxLayout()
            words.setSpacing(2)
            title = QLabel(tr(item.title), card)
            title.setProperty("role", "h3")
            text = QLabel(tr(item.text, key=key), card)
            text.setProperty("role", "hint")
            text.setWordWrap(True)
            words.addWidget(title)
            words.addWidget(text)
            grid.addLayout(words, row, 1)
            button = QPushButton(tr("去看看"), card)
            button.setAccessibleName(f"{tr('去看看')} · {tr(item.title)}")
            button.clicked.connect(partial(lambda one, _c=False: go(one), item))
            grid.addWidget(button, row, 2, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(grid)
        note = QLabel(tr(CHANGED), card)
        note.setProperty("role", "hint")
        note.setWordWrap(True)
        column.addWidget(note)
        foot = QHBoxLayout()
        foot.addStretch(1)
        done = QPushButton(tr("知道了"), card)
        done.setProperty("kind", "primary")
        done.clicked.connect(host.close_card)
        foot.addWidget(done)
        column.addLayout(foot)

    host.show_card(build, width=WIDTH, escape=host.close_card, enter=host.close_card)
