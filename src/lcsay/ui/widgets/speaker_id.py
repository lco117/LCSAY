"""扬声器通道页里认人相关的三张卡：说话人识别（开关与声纹库）、识别模型、VRChat 房间。

`SpeakerIdCard` 是第一张，另两张挂在它的 `model_card` / `room_card` 上，由页面依次摆放。
"""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLabel, QProgressBar, QPushButton, QWidget

from ... import model_cleanup, speaker_models
from ...i18n import tr
from .. import consent
from ..context import AppContext
from ..controllers import voice_models
from ..forms import Card, FormBuilder, hbox
from ..history.common import size_label
from .model_files import delete_button, move_button, path_label, path_row, show_path


class SpeakerIdCard(Card):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__("说话人识别", "只认扬声器通道里别人的声音，麦克风从不提取声纹。全部在本机计算，和翻译并行，不拖慢出字。", parent=parent)  # noqa: E501
        self.ctx = ctx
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
        form.combo("speaker_caution", "认人松紧",
                   [("safe", "宁可漏标"), ("more", "多标一点")], width=160)
        form.spin("speaker_new_after", "新声音攒够几句才编号", 1, 10, 1, width=96, unit="句")
        form.check("speaker_id_all", "短句、多人句也分、也标")
        form.hint("短句只认已编号的声音，多人句切开分别认。",
                  more="短句（人声不足 2 秒）的声纹不太准，只会标成已经编号的声音，认不出就空着，不新建人、不写进声纹库。多人混在一起的句子切开后分别认。需要打开会话历史；保存了录音时，切出的部分可以回放和手动标记。")  # noqa: E501
        form.check("speaker_live_id", "边说边猜是谁（暂定标签）")
        form.check("speaker_live_split", "中途换人就把字幕切成两句")
        form.hint("暂定标签带问号，说完以正式结果为准。",
                  more="大约听到 1.2 秒人声就先猜一次，之后每 0.5 秒用 1.5 秒的滑动窗口再算，只在已编号的声音里猜。窗口的声纹连续两次对不上这一段，就算换人。换人处切字幕只在本机识别时生效，Edge 识别只更新标签。")  # noqa: E501
        self.voices_btn = QPushButton(tr("打开声纹库"), self)
        self.voices_btn.clicked.connect(lambda: ctx.navigate.emit("history/voices"))
        row = QWidget(self)
        row.setLayout(hbox(self.voices_btn, -1))
        form.add_full(row)

        model = self.model_card = Card("说话人识别模型", parent=parent)
        form = self.model_form = FormBuilder(ctx, model.grid, model)
        self.voice = voice_models(ctx)
        form.combo("speaker_embed", "声纹模型",
                   [(m.id, m.label) for m in speaker_models.EMBED_MODELS.values()],
                   on_change=lambda _v: self._embed_switched(), width=200)
        self.embed_hint = QLabel("", model)
        self.embed_hint.setProperty("role", "hint")
        self.embed_hint.setWordWrap(True)
        form.add_full(self.embed_hint)
        self.state = QLabel("", model)
        form.add_row("状态", self.state)
        self.download_btn = QPushButton(tr("下载模型"), model)
        self.download_btn.clicked.connect(lambda: self.voice.start())
        self.cancel_btn = QPushButton(tr("中断"), model)
        self.cancel_btn.clicked.connect(lambda: self.voice.stop())
        self.delete_btn = delete_button(
            ctx, model, self.voice.delete, self.refresh,
            note="开着说话人识别时，下次启动后用到扬声器通道会再自动下载。")
        move = move_button(ctx, model, lambda: "speaker", lambda: self.voice.release(),
                           self.refresh, busy=lambda: self.voice.busy)
        holder = QWidget(model)
        holder.setLayout(hbox(self.download_btn, self.cancel_btn, self.delete_btn, -1))
        form.add_full(holder)
        self.progress = QProgressBar(model)
        self.progress.setRange(0, 100)
        self.progress.setFixedHeight(6)
        form.add_full(self.progress)
        self.hint = QLabel("", model)
        self.hint.setProperty("role", "hint")
        self.hint.setWordWrap(True)
        form.add_full(self.hint)
        self.path = path_label(model)
        form.add_full(path_row(model, self.path, move))

        rooms = self.room_card = Card("VRChat 房间", parent=parent)
        form = FormBuilder(ctx, rooms.grid, rooms)
        self.roster_switch = form.check(
            "vrchat_roster_enabled", "读取 VRChat 房间名单（标记说话人时直接选名字）",
            on_change=lambda _on: self._roster_changed())
        form.hint("只读本机的 VRChat 日志，不联网、不登录。",
                  more='开着时读 VRChat 写在本机的日志文件，拿到当前世界和房间里的名字：点「这是谁？」可以直接选；会话历史里标出换世界的时刻，会话没手动起名时用世界名。别人的名字只在你点选过、或打开下面的进出记录后才会存下来。进出记录开着时，指认「这是谁」能选当时在场、后来已下线的人；从名单点过名字的声音绑在这个名字上，他不在房间时，声音再像也不会被认成他。')  # noqa: E501
        start = rooms.grid.count()
        self.events_switch = form.check("vrchat_events_enabled",
                                        "把房间里的人记进会话历史（名单和进出）")
        form.hint("别人的名字和进出时间存在本机，导出会话时不带。")
        #: 第二个开关和它的说明：第一个开关开着才出现
        self.events_rows = form.widgets_since(start)
        self.room = QLabel("", rooms)
        self.room.setProperty("role", "hint")
        self.room.setWordWrap(True)
        form.add_full(self.room)
        self._room_timer = QTimer(self)
        self._room_timer.setInterval(2000)
        self._room_timer.timeout.connect(self._show_room)
        self._room_timer.start()
        self.voice.changed.connect(self.refresh)
        ctx.saved.connect(self.refresh)             # 记录设置里改了会话历史
        self.refresh()

    def _embed_switched(self) -> None:
        self.ctx.settings.speaker_embed_prompt = False
        self.voice.switched()
        self.refresh()

    def _switched(self, on: bool) -> None:
        consent.guard(self.ctx, consent.VOICE, bool(on))
        self.refresh()

    def _roster_changed(self) -> None:
        s = self.ctx.settings
        if not s.vrchat_roster_enabled and s.vrchat_events_enabled:   # 名单关了，记录跟着关
            s.vrchat_events_enabled = False
            self.events_switch.setChecked(False)
            self.ctx.schedule_save()
            self.ctx.settings_changed.emit("vrchat_events_enabled")
        journal = getattr(self.ctx.engine, "journal", None)
        if journal is not None:
            journal.roster.sync()
        self._show_room()

    def _show_room(self) -> None:
        on = self.ctx.settings.vrchat_roster_enabled
        for widget in self.events_rows:
            widget.setVisible(on)
        journal = getattr(self.ctx.engine, "journal", None)
        if not on or journal is None:
            self.room.setText(tr("打开后这里显示当前世界和人数"))
            return
        room = journal.roster.room()
        if room.world:
            text = tr("当前世界：{world} · 另有 {n} 人", world=room.world, n=len(room.players))
        else:
            text = tr("还没读到房间（VRChat 没在运行时就是这样）")
        self.room.setText(text)

    def _enable_history(self) -> None:
        self.ctx.settings.history_enabled = True
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("history_enabled")
        self.refresh()

    def refresh(self) -> None:
        """样子照着识别页的模型卡：状态、按钮、整条进度、一行说明。"""
        self.history_off.setVisible(not self.ctx.settings.history_enabled)
        self._show_room()
        s = self.ctx.settings
        info = speaker_models.status(s.speaker_embed)
        voice = self.voice
        self.embed_hint.setText(tr(speaker_models.embed_model(s.speaker_embed).hint))
        total = size_label(info["total_bytes"])
        if voice.busy:
            self.state.setText(tr("正在下载 · {size}", size=total))
            self.progress.setValue(voice.percent)
            self.hint.setText(f"{size_label(voice.have)} / {size_label(voice.total)}"
                              if voice.total else tr("开始下载…"))
        elif info["installed"]:
            self.state.setText(tr("已下载 · {size}", size=total))
            self.hint.setText("")                   # 上面的状态已经说清楚了
            self.progress.setValue(100)
        else:
            self.state.setText(tr("未下载 · 需要 {size}", size=total))
            self.hint.setText(voice.note or tr(
                "开着识别时，第一次用扬声器通道会自动下载；也可以现在点『下载模型』"))
            self.progress.setValue(
                int(info["present_bytes"] * 100 / max(1, info["total_bytes"])))
        self.hint.setVisible(bool(self.hint.text()))
        self.download_btn.setEnabled(not info["installed"] and not voice.busy)
        self.cancel_btn.setEnabled(voice.busy)
        self.delete_btn.setEnabled(not voice.busy and model_cleanup.speaker_deletable())
        show_path(self.path, info["dir"], "speaker")
