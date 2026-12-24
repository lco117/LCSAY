"""首页顶上的一条：更新之后多了什么。看过或点掉就不再出现。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from ...highlights import HIGHLIGHTS, mark_seen, unseen
from ...i18n import tr
from .. import icons
from ..context import AppContext
from ..history.common import icon_button


class NewsStrip(QFrame):
    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setProperty("role", "card")
        row = QHBoxLayout(self)
        row.setContentsMargins(18, 8, 8, 8)
        row.setSpacing(10)
        mark = QLabel(self)
        mark.setPixmap(icons.icon("star", ctx.tokens.accent, 16, 1.8).pixmap(16, 16))
        row.addWidget(mark)
        self.words = QLabel(self)
        self._text = tr("这次更新多了什么") + tr("：") + " · ".join(tr(h.title) for h in HIGHLIGHTS)
        self.words.setMinimumWidth(80)
        self.words.setToolTip(self._text)
        row.addWidget(self.words, 1)
        look = QPushButton(tr("看看"), self)
        look.clicked.connect(self._open)
        row.addWidget(look)
        close = icon_button("close", tr("不再提示"), self)
        close.clicked.connect(self._dismiss)
        row.addWidget(close)
        ctx.settings_changed.connect(self._on_setting)
        self.setVisible(unseen(ctx.settings))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.words.setText(self.words.fontMetrics().elidedText(
            self._text, Qt.TextElideMode.ElideRight, self.words.width()))

    def _on_setting(self, key: str) -> None:
        if key == "highlights_seen":
            self.setVisible(unseen(self.ctx.settings))

    def _open(self) -> None:
        from ..dialogs.news import show_news

        show_news(self.ctx)

    def _dismiss(self) -> None:
        mark_seen(self.ctx.settings)
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("highlights_seen")
