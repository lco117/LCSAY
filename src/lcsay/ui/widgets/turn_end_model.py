"""断句卡片里「判断说完了没有」用的模型：状态、下载、删除、换位置。开关打开时才显示。"""

from __future__ import annotations

import logging
import threading

from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from ... import model_move, turn_end
from ...i18n import tr
from ..context import AppContext
from ..forms import hbox
from ..history.common import size_label
from .model_files import delete_button, move_button, path_label, path_row, show_path

log = logging.getLogger("turn_end")


class TurnEndModelRows(QWidget):
    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.note = ""                          # 上次下载失败或中断的说明
        self.percent = 0
        self._cancel: threading.Event | None = None
        self.state = QLabel("", self)
        self.state.setProperty("role", "hint")
        self.state.setWordWrap(True)
        self.download_btn = QPushButton(tr("下载模型"), self)
        self.download_btn.clicked.connect(self.start)
        self.cancel_btn = QPushButton(tr("中断"), self)
        self.cancel_btn.clicked.connect(self.stop)
        self.delete_btn = delete_button(ctx, self, self._delete, self._changed)
        move = move_button(ctx, self, lambda: "turn", lambda: None, self._changed,
                           busy=lambda: self.busy)
        self.path = path_label(self)
        buttons = hbox(self.download_btn, self.cancel_btn, self.delete_btn, -1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.state)
        layout.addLayout(buttons)
        layout.addWidget(path_row(self, self.path, move))
        ctx.bridge.engine_event.connect(self._on_event)
        self.refresh()

    @property
    def busy(self) -> bool:
        return self._cancel is not None

    def switched(self, on: bool) -> None:
        """开关动了：打开时没有模型就下；有就让正在听的通道马上用上。"""
        if on and not turn_end.installed():
            self.start()
            return
        self._changed()

    def start(self) -> None:
        if self.busy:
            return
        cancel = self._cancel = threading.Event()
        self.note, self.percent = "", 0
        post = self.ctx.bridge.post
        last = [-1]

        def progress(have: int, total: int) -> None:
            percent = have * 100 // max(1, total)
            if percent != last[0]:
                last[0] = percent
                post("turn_model_progress", {"percent": percent})

        def work() -> None:
            from ...models import DownloadCanceled

            try:
                turn_end.download(progress, cancel)
            except DownloadCanceled:
                post("turn_model_done", {"canceled": True})
            except Exception as exc:            # noqa: BLE001
                log.warning("下载断句模型失败：%s", exc)
                post("turn_model_done", {"error": str(exc)})
            else:
                post("turn_model_done", {})

        self.refresh()
        threading.Thread(target=work, name="turn-model-download", daemon=True).start()

    def stop(self) -> None:
        if self._cancel is not None:
            self._cancel.set()

    def _delete(self) -> None:
        if not self.busy:
            model_move.delete("turn")

    def _changed(self) -> None:
        self.refresh()
        if self.ctx.speaker is not None:
            self.ctx.speaker.restart()

    def _on_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name == "turn_model_progress" and self.busy:
            self.percent = int(data.get("percent") or 0)
            self.refresh()
        elif name == "turn_model_done":
            self._cancel = None
            if data.get("error"):
                self.note = tr("下载失败：{err}", err=str(data["error"])[:80])
                self.ctx.flash(self.note)
                self.refresh()
            elif data.get("canceled"):
                self.note = tr("已中断（下次从断点继续）")
                self.refresh()
            else:
                self._changed()

    def refresh(self) -> None:
        self.setVisible(bool(self.ctx.settings.speaker_turn_end))
        have = turn_end.installed()
        size = size_label(turn_end.SIZE)
        if self.busy:
            text = f"{tr('正在下载 · {size}', size=size)} · {self.percent}%"
        elif have:
            text = tr("已下载 · {size}", size=size)
        else:
            text = self.note or tr("未下载 · 需要 {size}", size=size)
        self.state.setText(text)
        self.download_btn.setEnabled(not have and not self.busy)
        self.cancel_btn.setEnabled(self.busy)
        self.delete_btn.setEnabled(not self.busy and bool(model_move.files("turn")))
        show_path(self.path, turn_end.turn_dir(), "turn")
