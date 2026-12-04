"""会话历史页：会话卡片 → 聊天视图；另有声纹库、记录设置两个子页，底部是播放条。"""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QStackedWidget, QWidget

from ...i18n import tr
from ..context import AppContext
from ..history.chat_view import ChatView
from ..history.hub import ENRICH_REASONS, Hub
from ..history.list_view import SessionList
from ..history.player import PlayerBar
from ..history.setup_view import SetupView
from ..history.voices_view import VoicesView
from . import Page, PageSpec

#: 录着的时候页面最多这么久重画一次
REFRESH_MS = 900


class HistoryPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, scrollable=False, parent=parent)
        self.bar = PlayerBar(ctx, self)
        self.hub = Hub(ctx, self.bar, self)
        self.stack = QStackedWidget(self)
        self.sessions = SessionList(self.hub, self)
        self.chat = ChatView(self.hub, self)
        self.voices = VoicesView(self.hub, self)
        self.setup = SetupView(self.hub, self)
        for view in (self.sessions, self.chat, self.voices, self.setup):
            self.stack.addWidget(view)
        self.body.addWidget(self.stack, 1)
        self.body.addWidget(self.bar)

        self.sessions.opened.connect(self.open_session)
        self.sessions.voices_requested.connect(lambda: self.show_view(self.voices))
        self.sessions.settings_requested.connect(lambda: self.show_view(self.setup))
        for view in (self.chat, self.voices, self.setup):
            view.back.connect(lambda: self.show_view(self.sessions))
        self.hub.changed.connect(self.refresh)

        self._later = QTimer(self)
        self._later.setSingleShot(True)
        self._later.setInterval(REFRESH_MS)
        self._later.timeout.connect(self._auto_refresh)
        ctx.bridge.engine_event.connect(self._on_engine_event)

    def show_view(self, view: QWidget) -> None:
        self.stack.setCurrentWidget(view)
        self.refresh()

    def open_session(self, sid: str) -> None:
        self.stack.setCurrentWidget(self.chat)
        self.chat.open(sid)

    def refresh(self) -> None:
        view = self.stack.currentWidget()
        if view is self.sessions:
            self.sessions.refresh()
        elif view is self.chat:
            self.chat.refresh()
        elif view is self.voices:
            self.voices.refresh()
        else:
            self.setup.refresh()

    def on_shown(self) -> None:
        self.refresh()

    def hideEvent(self, event) -> None:
        self._later.stop()
        if not self.window().isMinimized():
            self.bar.stop()
        super().hideEvent(event)

    def _auto_refresh(self) -> None:
        if not self.isVisible():
            return
        if QApplication.activePopupWidget() is not None:
            self._later.start()                 # 菜单或下拉开着：重画会把它抽走
            return
        if self.stack.currentWidget() is not self.setup:
            self.refresh()

    def _on_engine_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name in ("history_changed", "speaker_label"):
            if self.isVisible() and not self._later.isActive():
                self._later.start()
        elif name == "history_assigned":
            self._assigned(data)
        elif name.startswith("speaker_model_"):
            self.setup.on_event(name, data)

    def _assigned(self, data: dict) -> None:
        if data.get("error"):
            self.ctx.flash(tr("手动标记失败：{err}", err=str(data["error"])[:80]))
        elif data.get("why") in ENRICH_REASONS:
            self.ctx.flash(tr(ENRICH_REASONS[data["why"]]))
        elif data.get("backfilled"):
            self.ctx.flash(tr("已标记，并回头补标了 {n} 句", n=data["backfilled"]))
        else:
            self.ctx.flash(tr("已标记"))
        self.refresh()
