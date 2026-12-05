"""记录设置：记不记、存不存录音、保留多久、认不认人，以及说话人识别模型的下载。"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ... import speaker_models
from ...i18n import tr
from ..controllers import voice_models
from ..forms import Card, FormBuilder, hbox
from .common import ScrollBody, icon_button, size_label
from .hub import Hub


class SetupView(QWidget):
    back = Signal()

    def __init__(self, hub: Hub, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub = hub
        ctx = hub.ctx
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        head = QHBoxLayout()
        back = icon_button("back", tr("返回会话列表"), self)
        back.clicked.connect(self.back)
        head.addWidget(back)
        title = QLabel(tr("记录设置"), self)
        title.setProperty("role", "h1")
        head.addWidget(title)
        head.addStretch(1)
        column.addLayout(head)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = ScrollBody(scroll)
        body = QVBoxLayout(inner)
        body.setContentsMargins(0, 0, 8, 0)
        body.setSpacing(14)
        scroll.setWidget(inner)
        column.addWidget(scroll, 1)

        record = Card("会话历史", "每次启动算一场会话。麦克风和扬声器通道的识别结果会记下来，图像识别不记。", parent=inner)  # noqa: E501
        form = FormBuilder(ctx, record.grid, record)
        form.check("history_enabled", "记录会话历史")
        form.check("history_audio", "保存每句录音（用于回放）")
        form.spin("history_keep_days", "录音保留天数（0 = 永久）", 0, 3650, 1)
        form.spin("history_max_gb", "录音容量上限 GB", 0.1, 200.0, 0.5)
        form.hint("过期录音自动清理，文字记录不删。",
                  more='超出天数或容量的录音在下次启动或继续录制时清理，文字记录不删；收藏的会话不清理。回放时扬声器通道会暂时静音，免得把回放又认一遍。')
        body.addWidget(record)

        speaker = Card("说话人识别", "只认扬声器通道里别人的声音，麦克风从不提取声纹。全部在本机计算，和翻译并行，不拖慢出字。", parent=inner)  # noqa: E501
        sform = FormBuilder(ctx, speaker.grid, speaker)
        sform.check("speaker_id_enabled", "识别扬声器通道的说话人",
                    on_change=lambda _on: self.refresh())
        sform.hint("太短或多人混在一起的句子不标。",
                  more='短句（人声不足 2 秒）和多人混在一起的句子不标。需要打开会话历史；声纹库会为每条声纹保留一小段试听音频。保存了录音时，多人句还会切出单人部分供回放和手动标记。')  # noqa: E501
        self.state = QLabel("", speaker)
        sform.add_row("识别模型", self.state)
        self.download_btn = QPushButton(tr("下载模型"), speaker)
        self.voice = voice_models(ctx)
        self.download_btn.clicked.connect(lambda: self.voice.start())
        self.cancel_btn = QPushButton(tr("中断"), speaker)
        self.cancel_btn.clicked.connect(lambda: self.voice.stop())
        holder = QWidget(speaker)
        holder.setLayout(hbox(self.download_btn, self.cancel_btn, -1))
        sform.add_full(holder)
        self.progress = QProgressBar(speaker)
        self.progress.setRange(0, 100)
        self.progress.setFixedHeight(6)
        sform.add_full(self.progress)
        self.hint = QLabel("", speaker)
        self.hint.setProperty("role", "hint")
        self.hint.setWordWrap(True)
        sform.add_full(self.hint)
        body.addWidget(speaker)
        body.addStretch(1)
        self.voice.changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        """样子照着识别页的模型卡：状态、按钮、整条进度、一行说明。"""
        info = speaker_models.status()
        voice = self.voice
        total = size_label(info["total_bytes"])
        if voice.busy:
            self.state.setText(tr("正在下载 · {size}", size=total))
            self.progress.setValue(voice.percent)
            self.hint.setText(f"{size_label(voice.have)} / {size_label(voice.total)}"
                              if voice.total else tr("开始下载…"))
        elif info["installed"]:
            self.state.setText(tr("已下载 · {size}", size=total))
            self.hint.setText(tr("下载完成 · {size} · 认人时自动加载 · {path}",
                                 size=total, path=info["dir"]))
            self.progress.setValue(100)
        else:
            self.state.setText(tr("未下载 · 需要 {size}", size=total))
            self.hint.setText(voice.note or tr(
                "开着识别时，第一次用扬声器通道会自动下载；也可以现在点『下载模型』（下载到 {path}）",  # noqa: E501
                path=info["dir"]))
            self.progress.setValue(
                int(info["present_bytes"] * 100 / max(1, info["total_bytes"])))
        self.download_btn.setEnabled(not info["installed"] and not voice.busy)
        self.cancel_btn.setEnabled(voice.busy)
