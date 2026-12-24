"""扬声器通道页里认人相关的几张卡：说话人识别（总开关与声纹库）、认人规则、边说边认人、识别模型。

`SpeakerIdCard` 是第一张，全部按顺序放在它的 `cards` 里，由页面依次摆放。
后面几张没打开总开关时用不上，不显示。
"""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QProgressBar, QPushButton, QWidget

from ... import model_cleanup, speaker_models
from ...i18n import tr
from .. import consent
from ..context import AppContext
from ..controllers import voice_models
from ..forms import Card, FormBuilder, hbox
from ..history.common import size_label
from .controls import HelpDot
from .model_files import delete_button, model_row, move_button, show_buttons, show_place


class SpeakerIdCard(Card):
    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__("说话人识别", parent=parent, tip="只认扬声器通道里别人的声音，麦克风从不提取声纹。全部在本机计算，和翻译并行，不拖慢出字。")  # noqa: E501
        self.ctx = ctx
        self.voice = voice_models(ctx)
        form = self.form = FormBuilder(ctx, self.grid, self)
        form.check("speaker_id_enabled", "识别扬声器通道的说话人",
                   on_change=self._switched)
        # 认人要靠会话历史：关着时把原因和开关一起摆出来
        self.history_off = QWidget(self)
        note = QLabel(tr("会话历史没开，认不了人。"), self.history_off)
        note.setProperty("role", "hint")
        enable = QPushButton(tr("开启会话历史"), self.history_off)
        enable.clicked.connect(self._enable_history)
        row_off = hbox(note, enable, -1)
        row_off.setContentsMargins(0, 0, 0, 0)
        self.history_off.setLayout(row_off)
        form.add_full(self.history_off)
        self.voices_btn = QPushButton(tr("打开声纹库"), self)
        self.voices_btn.clicked.connect(lambda: ctx.navigate.emit("history/voices"))
        row = QWidget(self)
        row.setLayout(hbox(self.voices_btn, -1))
        form.add_full(row)
        self.rules_card = self._rules(parent)
        self.live_card = self._live(parent)
        self.model_card = self._model(parent)
        self.cards = (self, self.rules_card, self.live_card, self.model_card)
        self.voice.changed.connect(self.refresh)
        ctx.saved.connect(self.refresh)             # 记录设置里改了会话历史
        self.refresh()

    def _rules(self, parent: QWidget) -> Card:
        card = Card("认人规则", parent=parent)
        form = FormBuilder(self.ctx, card.grid, card)
        form.combo("speaker_caution", "认人松紧",
                   [("safe", "宁可漏标"), ("more", "多标一点")], width=160)
        form.spin("speaker_new_after", "新声音攒够几句才编号", 1, 10, 1, width=96, unit="句")
        form.check("speaker_id_all", "短句、多人句也分、也标", tip=(
            "短句只认已编号的声音，多人句切开分别认。",
            "短句（人声不足 2 秒）的声纹不太准，只会标成已经编号的声音，认不出就空着，不新建人、不写进声纹库。多人混在一起的句子切开后分别认。需要打开会话历史；保存了录音时，切出的部分可以回放和手动标记。"))  # noqa: E501
        return card

    def _live(self, parent: QWidget) -> Card:
        card = Card("边说边认人", parent=parent, tip=(
            "暂定标签带问号，说完以正式结果为准。",
            "大约听到 1.2 秒人声就先猜一次，之后每 0.5 秒用 1.5 秒的滑动窗口再算，只在已编号的声音里猜。窗口的声纹连续两次对不上这一段，就算换人。换人处切字幕只在本机识别时生效，Edge 识别只更新标签。"))  # noqa: E501
        form = FormBuilder(self.ctx, card.grid, card)
        form.check("speaker_live_id", "边说边猜是谁（暂定标签）",
                   on_change=lambda _on: self.refresh())
        start = card.grid.count()
        form.check("speaker_live_split", "中途换人就把字幕切成两句")
        self.split_rows = form.widgets_since(start)
        return card

    def _model(self, parent: QWidget) -> Card:
        ctx = self.ctx
        card = Card("说话人识别模型", parent=parent,
                    tip="开着识别时，第一次用扬声器通道会自动下载；也可以现在点『下载模型』")
        form = self.model_form = FormBuilder(ctx, card.grid, card)
        embed = form.combo("speaker_embed", None,
                           [(m.id, m.label) for m in speaker_models.EMBED_MODELS.values()],
                           on_change=lambda _v: self._embed_switched(), width=200)
        self.embed_dot = HelpDot("", card)
        form.add_row("声纹模型", hbox(embed, self.embed_dot, -1))
        self.state = QLabel("", card)
        self.download_btn = QPushButton(tr("下载模型"), card)
        self.download_btn.clicked.connect(lambda: self.voice.start())
        self.cancel_btn = QPushButton(tr("中断"), card)
        self.cancel_btn.clicked.connect(lambda: self.voice.stop())
        self.delete_btn = delete_button(
            ctx, card, self.voice.delete, self.refresh,
            note="开着说话人识别时，下次启动后用到扬声器通道会再自动下载。")
        self.move_btn = move_button(ctx, card, lambda: "speaker", lambda: self.voice.release(),
                                    self.refresh, busy=lambda: self.voice.busy)
        form.add_row("状态", model_row(self.state, self.download_btn, self.cancel_btn,
                                       self.delete_btn, self.move_btn))
        self.progress = QProgressBar(card)
        self.progress.setRange(0, 100)
        self.progress.setFixedHeight(6)
        form.add_full(self.progress)
        self.hint = QLabel("", card)
        self.hint.setProperty("role", "hint")
        self.hint.setWordWrap(True)
        form.add_full(self.hint)
        return card

    def _embed_switched(self) -> None:
        self.ctx.settings.speaker_embed_prompt = False
        self.voice.switched()
        self.refresh()

    def _switched(self, on: bool) -> None:
        consent.guard(self.ctx, consent.VOICE, bool(on))
        self.refresh()

    def _enable_history(self) -> None:
        self.ctx.settings.history_enabled = True
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("history_enabled")
        self.refresh()

    def refresh(self) -> None:
        s = self.ctx.settings
        voice, on = self.voice, s.speaker_id_enabled
        self.history_off.setVisible(not s.history_enabled)
        self.rules_card.setVisible(on)
        self.live_card.setVisible(on)
        for widget in self.split_rows:
            widget.setVisible(s.speaker_live_id)
        deletable = not voice.busy and model_cleanup.speaker_deletable()
        self.model_card.setVisible(on or voice.busy or deletable)   # 关掉后还能来这里删模型
        info = speaker_models.status(s.speaker_embed)
        self.embed_dot.set_tip(speaker_models.embed_model(s.speaker_embed).hint)
        total = size_label(info["total_bytes"])
        note = voice.note
        if voice.busy:
            self.state.setText(tr("正在下载 · {size}", size=total))
            self.progress.setValue(voice.percent)
            note = (f"{size_label(voice.have)} / {size_label(voice.total)}"
                    if voice.total else tr("开始下载…"))
        elif info["installed"]:
            self.state.setText(tr("已下载 · {size}", size=total))
            note = ""                               # 上面的状态已经说清楚了
        else:
            self.state.setText(tr("未下载 · 需要 {size}", size=total))
        self.progress.setVisible(voice.busy)
        self.hint.setText(note)
        self.hint.setVisible(bool(note))
        show_buttons({self.download_btn: not info["installed"] and not voice.busy,
                      self.cancel_btn: voice.busy, self.delete_btn: deletable,
                      self.move_btn: not voice.busy})
        show_place(self.state, info["dir"], "speaker")
