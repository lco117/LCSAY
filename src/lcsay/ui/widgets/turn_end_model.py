"""断句卡片里断句模型的几行：状态、下载、删除、换位置。开关打开时才显示。"""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from ... import model_move, turn_end
from ...i18n import tr
from ..context import AppContext
from ..forms import hbox
from ..history.common import size_label
from ..small_models import SmallModel, small_models
from .model_files import delete_button, move_button, path_label, path_row, show_path


def state_text(model: SmallModel) -> str:
    size = size_label(model.size)
    if model.busy:
        return f"{tr('正在下载 · {size}', size=size)} · {model.percent}%"
    if model.installed():
        return tr("已下载 · {size}", size=size)
    return model.note or tr("未下载 · 需要 {size}", size=size)


class TurnEndModelRows(QWidget):
    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.models = small_models(ctx)
        self.model = self.models.turn
        self.state = QLabel("", self)
        self.state.setProperty("role", "hint")
        self.state.setWordWrap(True)
        self.download_btn = QPushButton(tr("下载模型"), self)
        self.download_btn.clicked.connect(self.model.start)
        self.cancel_btn = QPushButton(tr("中断"), self)
        self.cancel_btn.clicked.connect(self.model.stop)
        self.delete_btn = delete_button(ctx, self, self._delete, self._changed)
        move = move_button(ctx, self, lambda: "turn", lambda: None, self._changed,
                           busy=lambda: self.model.busy)
        self.path = path_label(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.state)
        layout.addLayout(hbox(self.download_btn, self.cancel_btn, self.delete_btn, -1))
        layout.addWidget(path_row(self, self.path, move))
        self.model.changed.connect(self.refresh)
        self.refresh()

    def switched(self, on: bool) -> None:
        """开关动了：打开时没有模型就下；有就让正在听的通道马上用上。"""
        if on and not self.model.installed():
            self.model.start()
        self._changed()

    def _delete(self) -> None:
        if not self.model.busy:
            self.model.declined = True
            model_move.delete("turn")

    def _changed(self) -> None:
        self.refresh()
        self.models.apply()

    def refresh(self) -> None:
        self.setVisible(bool(self.ctx.settings.speaker_turn_end))
        busy, have = self.model.busy, self.model.installed()
        self.state.setText(state_text(self.model))
        self.download_btn.setEnabled(not have and not busy)
        self.cancel_btn.setEnabled(busy)
        self.delete_btn.setEnabled(not busy and bool(model_move.files("turn")))
        show_path(self.path, turn_end.turn_dir(), "turn")


class OverlapState(QLabel):
    """「多人」标记用的模型：装好了就不占地方，没装好才说一声。"""

    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__("", parent)
        self.ctx = ctx
        self.model = small_models(ctx).overlap
        self.setProperty("role", "hint")
        self.setWordWrap(True)
        self.model.changed.connect(self.refresh)
        self.refresh()

    def switched(self, on: bool) -> None:
        if on and not self.model.installed():
            self.model.start()
        self.refresh()

    def refresh(self) -> None:
        self.setText(state_text(self.model))
        s = self.ctx.settings
        self.setVisible(bool(s.speaker_overlap_mark or s.speaker_split_voices)
                        and not self.model.installed())
