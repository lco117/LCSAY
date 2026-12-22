"""注音页：中文拼音、日语读音各自在哪儿显示，日语词典，排版，当场预览。"""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QLabel, QLineEdit, QProgressBar, QPushButton, QWidget

from ... import furigana, ja_dict, romanize
from ...chunking import Inline, format_pair
from ...i18n import tr
from ...models import DownloadCanceled
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox
from ..widgets.model_files import delete_button, path_label, show_path
from . import Page, PageSpec

log = logging.getLogger("ui.annotate")


class AnnotatePage(Page):
    #: 后台下载线程 → 界面
    progress = Signal(int, int)         # 已下字节, 总字节
    downloaded = Signal(str)            # 空串 = 成功或中断
    warmed = Signal()                   # 词典进内存了

    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self.forms: list[FormBuilder] = []
        self._cancel: threading.Event | None = None
        self._note = ""
        self._warming = False

        card = Card("中文加拼音",
                    "给中文标出拼音，方便照着念。要哪里显示就打开哪一项。",
                    parent=self)
        form = self._form(card)
        form.check("pinyin_enabled", "在 VRChat 气泡的中文译文下方加拼音", on_change=self._changed)
        form.check("speaker_pinyin_enabled", "在扬声器窗口的中文译文下方加拼音",
                   on_change=self._changed)
        form.check("pinyin_source_enabled", "在 VRChat 气泡的中文原话下方加拼音",
                   on_change=self._changed)
        form.check("speaker_pinyin_source_enabled", "在扬声器窗口里对方的中文原话下方加拼音",
                   on_change=self._changed)
        form.text_area("pinyin_overrides", "读错了在这改", rows=3, on_change=self._changed)
        form.hint("一行一个，如 重庆=chóng qìng。")
        self.body.addWidget(card)

        card = Card("日语加读音", "给日语标出罗马字或平假名。要先下载下面的日语词典。", parent=self)
        form = self._form(card)
        form.check("ja_bubble_enabled", "在 VRChat 气泡的日语译文下方加读音",
                   on_change=self._changed)
        form.check("ja_speaker_enabled", "在扬声器窗口的日语译文下方加读音",
                   on_change=self._changed)
        form.check("ja_bubble_source_enabled", "在 VRChat 气泡的日语原话下方加读音",
                   on_change=self._changed)
        form.check("ja_source_enabled", "在扬声器窗口里对方的日语原话下方加读音",
                   on_change=self._changed)
        form.combo("ja_reading", "读音写成", [("romaji", "罗马字"), ("kana", "平假名")],
                   on_change=self._changed, width=180)
        form.text_area("ja_overrides", "读错了在这改", rows=3, on_change=self._changed)
        form.hint("一行一个，如 一人=ひとり。人名和多音词容易读错。")
        self.body.addWidget(card)

        card = Card("日语词典", "只有日语读音需要它；约 19 MB，解开约 112 MB。", parent=self)
        self.anchors["ja_dict"] = card
        form = self._form(card)
        self.state = QLabel("", card)
        form.add_row("状态", self.state)
        self.download_btn = QPushButton(tr("下载词典"), card)
        self.download_btn.clicked.connect(self._download)
        self.cancel_btn = QPushButton(tr("中断"), card)
        self.cancel_btn.clicked.connect(self._stop)
        self.delete_btn = delete_button(ctx, card, ja_dict.remove, self._refresh, text="删除词典")
        holder = QWidget(card)
        holder.setLayout(hbox(self.download_btn, self.cancel_btn, self.delete_btn, -1))
        form.add_full(holder)
        self.bar = QProgressBar(card)
        self.bar.setRange(0, 100)
        self.bar.setFixedHeight(6)
        form.add_full(self.bar)
        self.path = path_label(card)
        form.add_full(self.path)
        self.body.addWidget(card)

        card = Card("排版和预览", parent=self)
        form = self._form(card)
        form.combo("annotate_inline", "注音放在",
                   [(False, "另起一行（默认）"), (True, "和正文同一行")],
                   on_change=self._changed, width=220)
        form.hint("这一项管扬声器窗口和剪贴板；气泡的排法在「发送与悬浮条」页改。")
        self.sample = QLineEdit("今日はいい天気ですね。", card)
        form.add_row("试一句译文", self.sample)
        self.result = QLabel("", card)
        self.result.setWordWrap(True)
        form.add_row("显示成", self.result)
        form.hint("气泡的原话注音要气泡里带原话才看得到。")
        self.body.addWidget(card)
        self.body.addStretch(1)

        self.sample.textChanged.connect(lambda _t: self._preview())
        self.progress.connect(self._on_progress)
        self.downloaded.connect(self._on_downloaded)
        self.warmed.connect(self._on_warmed)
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
        busy = self._cancel is not None
        ready = ja_dict.installed()
        if not busy:
            self.state.setText(self._note or (tr("已下载") if ready else tr("未下载")))
            self.bar.setValue(100 if ready else 0)
        self.download_btn.setEnabled(not busy and not ready)
        self.cancel_btn.setEnabled(busy)
        self.delete_btn.setEnabled(not busy and ready)
        show_path(self.path, ja_dict.folder())
        self._preview()

    def _preview(self) -> None:
        """样例按当前写法和排版显示；不看开关，好让人先看效果再决定开不开。"""
        s = self.ctx.settings
        text = self.sample.text()
        japanese = furigana.is_japanese(text)
        if japanese and ja_dict.pending():
            self.result.setText(tr("正在加载词典…"))
            if self.isVisible():
                self._warm()
            return
        try:
            if japanese:
                roman = furigana.annotate(text, s.ja_reading, s.ja_overrides)
            else:
                roman = romanize.to_pinyin(text, s.pinyin_overrides)
        except Exception as exc:  # noqa: BLE001 - 预览出错不能影响页面
            log.info("注音预览失败：%s", exc)
            roman = ""
        if roman and s.annotate_inline:
            roman = Inline(roman)
        self.result.setText(format_pair(text, "", False, roman, bare=True) if roman else "—")

    def _warm(self) -> None:
        """首次加载词典要几秒，放后台，页面照常能点。"""
        if self._warming:
            return
        self._warming = True

        def work() -> None:
            ja_dict.tokenizer()
            self.warmed.emit()

        threading.Thread(target=work, name="ja-dict-load", daemon=True).start()

    def _on_warmed(self) -> None:
        self._warming = False
        self._preview()

    def _download(self) -> None:
        if self._cancel is not None:
            return
        cancel = self._cancel = threading.Event()
        self._note = ""
        self.state.setText(tr("正在下载 {n}%", n=0))
        self._refresh()

        def work() -> None:
            try:
                ja_dict.download(lambda have, total: self.progress.emit(have, total), cancel)
            except DownloadCanceled:
                self.downloaded.emit("")
            except Exception as exc:  # noqa: BLE001
                log.warning("下载日语词典失败：%s", exc)
                self.downloaded.emit(str(exc)[:120] or type(exc).__name__)
            else:
                self.downloaded.emit("")

        threading.Thread(target=work, name="ja-dict", daemon=True).start()

    def _stop(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
            self.cancel_btn.setEnabled(False)

    def _on_progress(self, have: int, total: int) -> None:
        percent = int(have * 100 / total) if total else 0
        self.bar.setValue(percent)
        # 下完还要解压、编译词典，停在 100% 的那十来秒得说清楚在干什么
        self.state.setText(tr("正在准备词典…") if percent >= 100 else
                           tr("正在下载 {n}%", n=percent))

    def _on_downloaded(self, error: str) -> None:
        self._cancel = None
        self._note = tr("下载失败：{err}", err=error) if error else ""
        self._refresh()
