"""「发送与悬浮条」页里的本机接口卡片。"""

from __future__ import annotations

import webbrowser

from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from ...i18n import tr
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox


class LocalApiCard(Card):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__("实时接口（OBS 字幕、给别的软件用）",
                         "把识别和译文交给本机上的其它软件。只能从这台电脑访问，要带口令。",
                         parent=parent)
        self.ctx = ctx
        form = self.form = FormBuilder(ctx, self.grid, self)
        self.switch = form.check("api_enabled", "开启实时接口", on_change=lambda _on: self._sync())
        self.port = form.spin("api_port", "端口", 1024, 65535, 1, width=110,
                              on_change=lambda _v: self._sync())
        self.port.setKeyboardTracking(False)        # 敲完回车或移开焦点才重开服务
        self.state = QLabel("", self)
        self.state.setProperty("role", "hint")
        self.state.setWordWrap(True)
        form.add_full(self.state)
        self.copy_overlay = QPushButton(tr("复制字幕页地址"), self)
        self.copy_overlay.setProperty("kind", "primary")
        self.copy_overlay.clicked.connect(self._copy_overlay)
        self.copy_token = QPushButton(tr("复制口令"), self)
        self.copy_token.clicked.connect(self._copy_token)
        self.renew = QPushButton(tr("换一个口令"), self)
        self.renew.clicked.connect(self._renew)
        self.help = QPushButton(tr("接口说明"), self)
        self.help.clicked.connect(self._open_help)
        holder = QWidget(self)
        holder.setLayout(hbox(self.copy_overlay, self.copy_token, self.renew, self.help, -1))
        form.add_full(holder)
        form.check("api_history", "允许通过接口读取会话历史")
        form.check("api_control", "允许通过接口控制（打字发送、开关通道）")
        form.hint("给 Stream Deck、脚本用。拿到口令的程序就能替你往气泡里发话。")
        form.hint("OBS：来源里加「浏览器」，贴上字幕页地址，宽 1280、高 360 左右。口令等于钥匙，别发给别人。")  # noqa: E501
        if ctx.local_api is not None:
            ctx.local_api.changed.connect(self.refresh)
        self.refresh()

    def _sync(self) -> None:
        if self.ctx.local_api is not None:
            self.ctx.local_api.sync()
        self.refresh()

    def refresh(self) -> None:
        api = self.ctx.local_api
        running = api is not None and api.running
        if api is not None and api.running:
            text = tr("已开启：{url}", url=api.base_url())
        elif api is not None and api.error:
            text = api.error
        else:
            text = tr("没有开启")
        self.state.setText(text)
        for button in (self.copy_overlay, self.copy_token, self.renew, self.help):
            button.setEnabled(running)

    def _copy_overlay(self) -> None:
        if self.ctx.local_api is not None:
            QApplication.clipboard().setText(self.ctx.local_api.overlay_url())
            self.ctx.flash(tr("字幕页地址已复制（里面带着口令）"))

    def _copy_token(self) -> None:
        QApplication.clipboard().setText(self.ctx.settings.api_token)
        self.ctx.flash(tr("口令已复制"))

    def _renew(self) -> None:
        from ... import local_api

        self.ctx.settings.api_token = local_api.new_token()
        self.ctx.schedule_save()
        self._sync()
        self.ctx.flash(tr("口令已更换，原来贴出去的地址失效了"))

    def _open_help(self) -> None:
        if self.ctx.local_api is not None:
            webbrowser.open(self.ctx.local_api.base_url())
