"""注音页：在哪显示、中文拼音与日语读音的设置、日语词典下载、当场预览。"""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QLabel, QLineEdit, QPushButton, QWidget

from ... import furigana, ja_dict, romanize
from ...i18n import tr
from ..context import AppContext
from ..forms import Card, FormBuilder
from . import Page, PageSpec

log = logging.getLogger("ui.annotate")


class AnnotatePage(Page):
    #: 后台下载线程 → 界面
    progress = Signal(int)
    downloaded = Signal(str)            # 空串 = 成功

    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self.forms: list[FormBuilder] = []
        self._busy = False

        card = Card("在哪里显示", parent=self)
        form = self._form(card)
        form.check("pinyin_enabled", "VRChat 气泡里的译文带注音（译文 / 注音 / (原文) 分三行）")
        form.check("speaker_pinyin_enabled", "扬声器窗口带注音")
        form.hint("气泡只给译文注音；扬声器窗口里，对方说的日语原文也会注音。气泡开着双语时不注音。")
        self.body.addWidget(card)

        card = Card("中文：拼音", parent=self)
        form = self._form(card)
        form.text_area("pinyin_overrides", "拼音纠正", rows=3, on_change=self._changed)
        form.hint("纠错一行一个，如 重庆=chóng qìng。")
        self.body.addWidget(card)

        card = Card("日语：读音", parent=self)
        form = self._form(card)
        form.combo("ja_reading", "注法", [("romaji", "罗马字"), ("kana", "平假名")],
                   on_change=self._changed, width=180)
        self.state = form.hint("")
        self.download_btn = QPushButton(tr("下载日语词典"), card)
        self.download_btn.clicked.connect(self._download)
        form.add_row("", self.download_btn, stretch=False)
        form.text_area("ja_overrides", "读音纠正", rows=3, on_change=self._changed)
        form.hint("纠错一行一个，如 一人=ひとり。人名和多音词容易读错。")
        self.body.addWidget(card)

        card = Card("预览", parent=self)
        form = self._form(card)
        self.sample = QLineEdit("今日はいい天気ですね。", card)
        form.add_row("输入一句译文", self.sample)
        self.result = QLabel("", card)
        self.result.setWordWrap(True)
        form.add_row("注音", self.result)
        self.body.addWidget(card)
        self.body.addStretch(1)

        self.sample.textChanged.connect(lambda _t: self._preview())
        self.progress.connect(self._on_progress)
        self.downloaded.connect(self._on_downloaded)
        ctx.settings_changed.connect(self._changed)
        self._refresh()

    def _form(self, card: Card) -> FormBuilder:
        form = FormBuilder(self.ctx, card.grid, card)
        self.forms.append(form)
        return form

    def _changed(self, _value: object = None) -> None:
        self._preview()

    def on_shown(self) -> None:
        self._refresh()

    def _refresh(self) -> None:
        ready = ja_dict.installed()
        self.download_btn.setVisible(not ready)
        self.download_btn.setEnabled(not self._busy)
        if not self._busy:
            self.state.setText(tr("日语词典已就绪。") if ready else
                               tr("需要先下载日语词典（约 19 MB，解开约 112 MB）。"))
        self._preview()

    def _preview(self) -> None:
        s = self.ctx.settings
        text = self.sample.text()
        try:
            if furigana.is_japanese(text):
                line = furigana.annotate(text, s.ja_reading, s.ja_overrides)
            else:
                line = romanize.to_pinyin(text, s.pinyin_overrides)
        except Exception as exc:  # noqa: BLE001 - 预览出错不能影响页面
            log.info("注音预览失败：%s", exc)
            line = ""
        self.result.setText(line or "—")

    def _download(self) -> None:
        if self._busy:
            return
        self._busy = True
        self.download_btn.setEnabled(False)

        def work() -> None:
            try:
                ja_dict.download(lambda have, total: self.progress.emit(
                    int(have * 100 / total) if total else 0))
            except Exception as exc:  # noqa: BLE001
                log.warning("下载日语词典失败：%s", exc)
                self.downloaded.emit(str(exc)[:120] or type(exc).__name__)
                return
            self.downloaded.emit("")

        threading.Thread(target=work, name="ja-dict", daemon=True).start()

    def _on_progress(self, percent: int) -> None:
        # 下完还要编译词典，停在 100% 的那十来秒得说清楚在干什么
        self.state.setText(tr("正在准备词典…") if percent >= 100 else
                           tr("正在下载 {n}%", n=percent))

    def _on_downloaded(self, error: str) -> None:
        self._busy = False
        self._refresh()
        if error:
            self.state.setText(tr("下载失败：{err}", err=error))
