"""「这次更新多了什么」：几条新功能，每条配一张小图，能直接跳到对应的设置。"""

from __future__ import annotations

from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...highlights import HIGHLIGHTS, Highlight, mark_seen
from ...hotkey import format_hotkey
from ...i18n import tr
from ..context import AppContext
from . import news_art

WIDTH = 2 * news_art.W + 22 + 2 * 26 + 12       # 两列小图，加上中间和两边的空
COLUMNS = 2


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

    def tile(parent: QWidget, item: Highlight, key: str) -> QVBoxLayout:
        words = QVBoxLayout()
        words.setSpacing(4)
        picture = QLabel(parent)
        picture.setPixmap(news_art.draw(item.art, ctx.tokens, parent.devicePixelRatioF(), key))
        picture.setAccessibleName(tr(item.title))
        words.addWidget(picture)
        words.addSpacing(4)
        title = QLabel(tr(item.title), parent)
        title.setProperty("role", "h3")
        words.addWidget(title)
        text = QLabel(tr(item.text, key=key), parent)
        text.setProperty("role", "hint")
        text.setWordWrap(True)
        words.addWidget(text)
        words.addStretch(1)
        button = QPushButton(tr("去看看"), parent)
        button.setAccessibleName(f"{tr('去看看')} · {tr(item.title)}")
        button.clicked.connect(partial(lambda one, _c=False: go(one), item))
        words.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        return words

    def build(card: QFrame, column: QVBoxLayout) -> None:
        head = QLabel(tr("这次更新多了什么"), card)
        head.setProperty("role", "h2")
        column.addWidget(head)
        body = QWidget(card)
        grid = QGridLayout(body)
        grid.setContentsMargins(0, 0, 12, 0)
        grid.setHorizontalSpacing(22)
        grid.setVerticalSpacing(18)
        key = format_hotkey(ctx.settings.recall_hotkey)
        for at, item in enumerate(h for h in HIGHLIGHTS if key or "{key}" not in h.text):
            grid.addLayout(tile(body, item, key), at // COLUMNS, at % COLUMNS)
        body.adjustSize()
        area = QScrollArea(card)                # 窗口矮的时候放不下，滚着看
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidgetResizable(True)
        area.setWidget(body)
        room = max(200, host.window().height() - 230)       # 标题、按钮和卡片外面的空
        wide = WIDTH - 2 * 26
        tall = body.heightForWidth(wide) if body.hasHeightForWidth() else body.sizeHint().height()
        area.setFixedHeight(min(tall, room))
        column.addWidget(area)
        foot = QHBoxLayout()
        foot.addStretch(1)
        done = QPushButton(tr("知道了"), card)
        done.setProperty("kind", "primary")
        done.clicked.connect(host.close_card)
        foot.addWidget(done)
        column.addLayout(foot)

    host.show_card(build, width=WIDTH, escape=host.close_card, enter=host.close_card)
