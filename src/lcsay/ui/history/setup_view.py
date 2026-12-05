"""记录设置：记不记、存不存录音、保留多久、认不认人，以及说话人识别模型的下载。"""

from __future__ import annotations

import logging
import threading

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
from ..forms import Card, FormBuilder, hbox
from .common import ScrollBody, icon_button, size_label
from .hub import Hub

log = logging.getLogger("ui.history")


class SetupView(QWidget):
    back = Signal()

    def __init__(self, hub: Hub, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub = hub
        ctx = hub.ctx
        self._cancel: threading.Event | None = None
        self._failed = ""                   # 上次下载失败或中断的说明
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
                  more='超出天数或容量的录音在下次启动或继续录制时清理，文字记录不删；永久保留的会话不清理。回放时扬声器通道会暂时静音，免得把回放又认一遍。')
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
        self.download_btn.clicked.connect(self._download)
        self.cancel_btn = QPushButton(tr("中断"), speaker)
        self.cancel_btn.clicked.connect(self._stop_download)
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
        self.refresh()

    def refresh(self) -> None:
        """样子照着识别页的模型卡：状态、按钮、整条进度、一行说明。"""
        info = speaker_models.status()
        busy = self._cancel is not None
        total = size_label(info["total_bytes"])
        if busy:
            self.state.setText(tr("正在下载 · {size}", size=total))
        elif info["installed"]:
            self.state.setText(tr("已下载 · {size}", size=total))
            self.hint.setText(tr("下载完成 · {size} · 认人时自动加载 · {path}",
                                 size=total, path=info["dir"]))
        else:
            self.state.setText(tr("未下载 · 需要 {size}", size=total))
            self.hint.setText(self._failed or tr("点『下载模型』，支持断点续传（下载到 {path}）",
                                                 path=info["dir"]))
        if not busy:
            self.progress.setValue(
                100 if info["installed"]
                else int(info["present_bytes"] * 100 / max(1, info["total_bytes"])))
        self.download_btn.setEnabled(not info["installed"] and not busy)
        self.cancel_btn.setEnabled(busy)

    def _download(self) -> None:
        if self._cancel is not None:
            return
        cancel = self._cancel = threading.Event()
        self._failed = ""
        post = self.hub.ctx.bridge.post
        last = [-1]

        def progress(have: int, total: int) -> None:
            percent = int(have * 100 / max(1, total))
            if percent != last[0]:
                last[0] = percent
                post("speaker_model_progress", {"percent": percent, "have": have, "total": total})

        def work() -> None:
            from ...models import DownloadCanceled

            try:
                speaker_models.download(progress, cancel=cancel)
            except DownloadCanceled:
                post("speaker_model_done", {"canceled": True})
            except Exception as exc:            # noqa: BLE001
                log.warning("下载说话人识别模型失败：%s", exc)
                post("speaker_model_done", {"error": str(exc)})
            else:
                post("speaker_model_done", {})

        self.progress.setValue(0)
        self.hint.setText(tr("开始下载…"))
        self.refresh()
        threading.Thread(target=work, name="speaker-model-download", daemon=True).start()

    def _stop_download(self) -> None:
        if self._cancel is not None:
            self._cancel.set()

    def on_event(self, name: str, payload: dict) -> None:
        if name == "speaker_model_progress" and self._cancel is not None:
            self.progress.setValue(int(payload.get("percent") or 0))
            self.hint.setText(f"{size_label(int(payload.get('have') or 0))} / "
                              f"{size_label(int(payload.get('total') or 0))}")
        elif name == "speaker_model_done":
            self._cancel = None
            if payload.get("error"):
                self._failed = tr("下载失败：{err}", err=str(payload["error"])[:80])
            elif payload.get("canceled"):
                self._failed = tr("已中断（下次从断点继续）")
            else:
                journal = self.hub.journal
                if journal is not None:
                    journal.reset_models()
                self.hub.ctx.flash(tr("说话人识别模型已就绪"))
            self.refresh()
