"""会话历史页：会话卡片 → 聊天视图；另有声纹库、记录设置两个子页，底部是播放条。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QProgressDialog,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ..context import AppContext
from ..history.chat_view import ChatView
from ..history.hub import Hub
from ..history.list_view import SessionList
from ..history.player import PlayerBar
from ..history.setup_view import SetupView
from ..history.transfer import ask_export, ask_import
from ..history.voices_view import VoicesView
from ..widgets.finder import RowFlash, alive
from . import WIDE_MAX_W, Page, PageSpec

#: 录着的时候页面最多这么久重画一次
REFRESH_MS = 900
#: 停在会话列表时不用这么勤：每次都要重摆所有卡片
LIST_REFRESH_MS = 3000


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
        self.bar_box = QWidget(self)                 # 播放条的左右留白放这里，列表才能撑满页宽
        box = QVBoxLayout(self.bar_box)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(self.bar)
        self.body.addWidget(self.bar_box)
        self._pad()

        self.sessions.opened.connect(self.open_session)
        self.sessions.voices_requested.connect(lambda: self.show_view(self.voices))
        self.sessions.settings_requested.connect(lambda: self.show_view(self.setup))
        self.sessions.import_requested.connect(lambda: ask_import(self.hub, self))
        self.sessions.export_requested.connect(
            lambda sids: ask_export(self.hub, self, sids or None))
        for view in (self.chat, self.voices, self.setup):
            view.back.connect(lambda: self.show_view(self.sessions))
        self.hub.changed.connect(self.refresh)
        self._progress: QProgressDialog | None = None

        self._later = QTimer(self)
        self._later.setSingleShot(True)
        self._later.setInterval(REFRESH_MS)
        self._later.timeout.connect(self._auto_refresh)
        ctx.bridge.engine_event.connect(self._on_engine_event)

    def search_box(self) -> QLineEdit | None:
        view = self.stack.currentWidget()
        if view is self.chat:
            return self.chat.search
        return self.sessions.search if view is self.sessions else None

    def _show(self, view: QWidget) -> None:
        self.stack.setCurrentWidget(view)
        self._pad()

    def _pad(self) -> None:
        """聊天视图的顶栏要贴边，不留页边距；其它子页限宽居中。"""
        bar = self.bar_box.layout()
        assert bar is not None
        if self.stack.currentWidget() is self.chat:
            self.body.setContentsMargins(0, 0, 0, 0)
            bar.setContentsMargins(0, 0, 0, 0)
            self.body.setSpacing(0)
            return
        side = max(26, (self.width() - WIDE_MAX_W) // 2)
        if self.stack.currentWidget() is self.sessions:   # 会话列表自己留白，滚动条贴窗口边
            self.body.setContentsMargins(0, 0, 0, 0)
            bar.setContentsMargins(side, 0, side, 22)
        else:
            self.body.setContentsMargins(side, 22, side, 22)
            bar.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(14)

    def resizeEvent(self, event) -> None:
        self._pad()
        super().resizeEvent(event)

    def show_view(self, view: QWidget) -> None:
        self._show(view)
        self.refresh()

    def show_sub(self, name: str) -> None:
        if name == "voices":
            self.show_view(self.voices)
        elif name == "setup":
            self.show_view(self.setup)
            self.setup.to_top()

    def reveal(self, target: QWidget) -> bool:
        """设置都在「记录设置」那一层：先翻过去，再滚到那一项圈出来。"""
        if not self.setup.isAncestorOf(target):
            return super().reveal(target)
        self.show_view(self.setup)
        if not target.isVisibleTo(self):
            return False
        QTimer.singleShot(0, self, lambda: self._flash_setting(target))
        return True

    def _flash_setting(self, target: QWidget) -> None:
        inner = self.setup.area.widget()
        if inner is None or not alive(target):
            return
        for old in inner.findChildren(RowFlash):
            old.deleteLater()
        self.setup.area.ensureWidgetVisible(target, 0, self.setup.area.viewport().height() // 3)
        RowFlash(target, inner)

    def search_for(self, text: str) -> None:
        """回到会话列表，搜这几个字。"""
        self.show_view(self.sessions)
        self.sessions.search.setText(text)

    def open_session(self, sid: str, search: str = "") -> None:
        self._show(self.chat)
        self.chat.open(sid, search)

    def refresh(self) -> None:
        view = self.stack.currentWidget()
        if view is self.sessions:
            self.sessions.refresh()
        elif view is self.chat:
            self.chat.refresh()
        elif view is self.voices:
            self.voices.refresh()

    def warm(self) -> None:
        """后台查好、把列表先画出来：第一次点进来就是现成的。"""
        self.sessions.refresh_soon()

    def on_shown(self) -> None:
        if self.stack.currentWidget() is self.sessions:
            self.sessions.refresh_soon()        # 立刻切过来，不等查库
        else:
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
        self.on_shown()

    def _on_engine_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name in ("history_changed", "speaker_label"):
            if self.isVisible() and not self._later.isActive():
                listing = self.stack.currentWidget() is self.sessions
                self._later.start(LIST_REFRESH_MS if listing else REFRESH_MS)
        elif name == "history_assigned":
            self._assigned(data)
        elif name == "history_transfer":
            self._transfer(data)
        elif name == "history_reidentify":
            self._reidentify(data)

    def _progress_dialog(self, label: str, title: str) -> QProgressDialog:
        """耗时操作的进度窗：能点「取消」。"""
        dialog = self._progress
        if dialog is None:
            dialog = QProgressDialog(label, tr("取消"), 0, 100, self.window())
            dialog.setWindowTitle(title)
            dialog.setWindowModality(Qt.WindowModality.WindowModal)
            dialog.setMinimumDuration(0)
            dialog.setAutoClose(False)
            dialog.setAutoReset(False)
            dialog.canceled.connect(self._cancel_transfer)
            self._progress = dialog
        return dialog

    def _cancel_transfer(self) -> None:
        self.hub.cancel_transfer()
        if self._progress is not None:
            self._progress.setLabelText(tr("正在取消…"))
            self._progress.setCancelButton(None)

    def _close_progress(self) -> None:
        dialog, self._progress = self._progress, None
        if dialog is not None:
            dialog.canceled.disconnect()
            dialog.close()
            dialog.deleteLater()

    def _transfer(self, data: dict) -> None:
        exporting = data.get("what") != "import"        # 导出包，或者存成网页
        state = data.get("state")
        if state == "progress":
            dialog = self._progress_dialog(
                tr("正在导出…") if exporting else tr("正在导入…"),
                tr("导出会话") if exporting else tr("导入会话"))
            dialog.setValue(int(data.get("percent", 0)))
            return
        self._close_progress()
        self.hub.transfer_finished()
        if state == "error":
            err = str(data.get("error", ""))[:80]
            self.ctx.flash(tr("导出失败：{err}", err=err) if exporting
                           else tr("导入失败：{err}", err=err))
        elif data.get("cancelled"):
            self.ctx.flash(tr("已取消导出") if exporting else
                           tr("已取消导入，已导入 {n} 场", n=data.get("imported", 0)))
        elif data.get("what") == "page":
            path = str(data.get("path", ""))
            self.ctx.offer(tr("网页已存好：{name}", name=Path(path).name), tr("打开"),
                           lambda: self.ctx.open_path(path))
        elif exporting:
            self.ctx.flash(tr("已导出 {n} 场到 {name}", n=data.get("count", 0),
                              name=data.get("name", "")))
        else:
            text = tr("已导入 {n} 场，跳过 {skipped} 场（本机已有）",
                      n=data.get("imported", 0), skipped=data.get("skipped", 0))
            if data.get("failed"):
                text += tr("；{failed} 场失败：{err}", failed=data["failed"],
                           err=str(data.get("reason", ""))[:60])
            self.ctx.flash(text)
        self.refresh()

    def _reidentify(self, data: dict) -> None:
        if data.get("state") == "progress":
            self._progress_dialog(tr("正在重新识别…"), tr("重新识别")).setValue(
                int(data.get("percent", 0)))
            return
        self._close_progress()
        self.hub.reidentify_finished(data)
        self.refresh()

    def _assigned(self, data: dict) -> None:
        if data.get("error"):
            self.ctx.flash(tr("手动标记失败：{err}", err=str(data["error"])[:80]))
        elif "mark" in data:
            self.hub.mark_done(data["mark"])
        elif "undone" in data:
            self.ctx.flash(tr("已撤销") if data.get("ok") else tr("后面又改过，撤销不了了"))
        self.refresh()
