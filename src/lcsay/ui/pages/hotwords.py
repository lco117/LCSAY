"""热词表页：识别阶段的偏置词表。"""

from __future__ import annotations

import logging

from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from ...i18n import tr
from ...settings import HOTWORD_EXAMPLE, HOTWORD_MAX, HOTWORD_WARN, parse_hotwords
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox
from . import Page, PageSpec

log = logging.getLogger("ui.hotwords")


class HotwordsPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self._dirty = False
        # 关闭状态这一页只有开关本身（和屏幕翻译页一个规矩）
        head = Card(parent=self)
        head_form = FormBuilder(ctx, head.grid, head)
        self.enable_switch = head_form.check("hotword_enabled", "启用热词表",
                                             on_change=lambda _v: self._apply_visibility())
        # 选了 SenseVoice / Edge：没有塞词表的入口，开关置灰并说明（不假装生效）
        self.backend_note = head_form.hint("")
        self.backend_note.setWordWrap(True)
        self.body.addWidget(head)

        card = Card(parent=self)
        self.detail_card = card
        form = FormBuilder(ctx, card.grid, card)
        self.form = form
        form.hint("只决定识别成哪个写法，不改变翻译。",
                  more='热词只作用于识别阶段：它决定 ASR 把你的口语听成哪个写法（小玲 → 小绫、同古何人 → 桐谷和人），不改变翻译层怎么译。')  # noqa: E501
        self.text = form.text_area("hotwords", "热词表", rows=12, on_change=self._on_edit)
        self.text.setLineWrapMode(self.text.LineWrapMode.NoWrap)
        self.count_label = QLabel("", card)
        form.add_full(self.count_label)
        self.state_label = QLabel("", card)
        self.state_label.setProperty("role", "hint")
        self.state_label.setWordWrap(True)
        form.add_full(self.state_label)
        example = QPushButton(tr("填入示例"), card)
        example.clicked.connect(lambda: self.text.setPlainText(HOTWORD_EXAMPLE))
        clear = QPushButton(tr("清空"), card)
        clear.setProperty("kind", "ghost")
        clear.clicked.connect(self.text.clear)
        # 「保存」：没改动时灰着，一改就亮 —— 一眼看出改的东西生效了没有
        self.save_btn = QPushButton(tr("保存"), card)
        self.save_btn.setProperty("kind", "primary")
        self.save_btn.clicked.connect(self._apply_now)
        self.dirty_hint = QLabel("", card)
        self.dirty_hint.setProperty("role", "hint")
        holder = QWidget(card)
        holder.setLayout(hbox(example, clear, self.save_btn, 2, self.dirty_hint, -1))
        form.add_full(holder)
        form.hint("一行一个，只放名词，建议 60 条以内。",
                  more='建议 40~60 条以内。实测 cpu 后端每多 1 条约 +45 ms 预填充：10 条 1.56 s、40 条 2.89 s、120 条 8.8 s（裸跑 1.43 s，4.3 s 音频）；vulkan 后端几乎不涨。超过 {max} 条只取前 {max} 条，单条超过 40 字会被丢掉。',  # noqa: E501
                  max=HOTWORD_MAX)
        self.body.addWidget(card)
        self.body.addStretch(1)

        self._set_dirty(False)
        self.refresh_status()
        self._apply_visibility()

    def _apply_visibility(self) -> None:
        backend = self.ctx.settings.asr_backend
        unsupported = backend in ("sensevoice", "edge")
        self.enable_switch.setEnabled(not unsupported)
        self.backend_note.setVisible(unsupported)
        if backend == "edge":
            self.backend_note.setText(tr("当前识别后端是 Edge 在线识别，它不支持热词：这张表现在不会生效（内容保留）。到「语音识别」页换回 Qwen3-ASR 就恢复。"))  # noqa: E501
        elif unsupported:
            self.backend_note.setText(tr("当前识别后端是 SenseVoice，它不支持热词：这张表现在不会生效（内容保留）。到「语音识别」页换回 Qwen3-ASR 就恢复。"))  # noqa: E501
        self.detail_card.setVisible(bool(self.ctx.settings.hotword_enabled))
        self.refresh_status()

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = bool(dirty)
        self.save_btn.setEnabled(self._dirty)
        self.dirty_hint.setText(tr("有改动，点「保存」生效") if self._dirty else tr("已保存"))

    def _on_edit(self, _value: object) -> None:
        self.refresh_status()
        self._set_dirty(True)

    def _apply_now(self) -> None:
        """立即推给已加载的会话：不用重载模型，下一轮解码就用新表。"""
        self.ctx.save_now()
        info: dict = {}
        engine = self.ctx.engine
        if engine is not None:
            try:
                info = engine.apply_hotwords()
            except Exception as exc:            # noqa: BLE001
                log.info("推送热词表失败：%s", exc)
        self.refresh_status()
        count = info.get("count", len(parse_hotwords(self.text.toPlainText())))
        self._set_dirty(False)
        if info.get("loaded"):
            self.ctx.flash(tr("热词表已生效：{n} 条", n=count))
        else:
            self.ctx.flash(tr("已保存；模型未加载，热词表会在下次加载时带上"))

    def refresh_status(self) -> None:
        count = len(parse_hotwords(self.text.toPlainText()))
        if count > HOTWORD_WARN:
            text = tr("已输入 {n} 条 · 偏多：建议 40~60 条以内（cpu 后端每多一条约 +45 ms 预填充）", n=count)  # noqa: E501
            self.count_label.setProperty("role", "danger")
        else:
            text = tr("已输入 {n} 条 · 建议 40~60 条以内", n=count)
            self.count_label.setProperty("role", "hint")
        extra = tr("实际生效 {n} 条", n=min(count, HOTWORD_MAX)) if count > HOTWORD_MAX else ""
        self.count_label.setText(" · ".join(x for x in (text, extra) if x))
        style = self.count_label.style()
        style.unpolish(self.count_label)
        style.polish(self.count_label)

        engine = self.ctx.engine
        asr = engine.asr if engine is not None else None
        if self.ctx.settings.asr_backend == "sensevoice":
            state = tr("SenseVoice 不支持热词，这张表现在不生效。")
        elif self.ctx.settings.asr_backend == "edge":
            state = tr("Edge 在线识别不支持热词，这张表现在不生效。")
        elif not self.ctx.settings.hotword_enabled:
            state = tr("已关闭：整张表不生效（内容保留，勾上就恢复）。")
        elif asr is None:
            state = tr("模型未加载：下次加载时带上这张表。")
        elif getattr(asr, "supports_vocabulary", False):
            state = tr("已生效：当前会话在用 {n} 条热词，改完直接热更新，不用重载模型。",
                       n=len(asr.hotwords))
        else:
            state = tr("当前模型没有 vocabulary 能力，热词表不会生效（换支持该能力的模型才会变）。")
        self.state_label.setText(state)

    def on_shown(self) -> None:
        self._apply_visibility()
