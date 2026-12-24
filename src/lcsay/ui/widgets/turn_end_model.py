"""断句卡片里断句模型那一行：状态、下载、删除、换位置。开关打开时才显示。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from ... import model_move, turn_end
from ...i18n import tr
from ..context import AppContext
from ..history.common import size_label
from ..small_models import SmallModel, small_models
from .model_files import delete_button, model_row, move_button, show_buttons, show_place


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
        self.download_btn = QPushButton(tr("下载模型"), self)
        self.download_btn.clicked.connect(self.model.start)
        self.cancel_btn = QPushButton(tr("中断"), self)
        self.cancel_btn.clicked.connect(self.model.stop)
        self.delete_btn = delete_button(ctx, self, self._delete, self._changed)
        move = move_button(ctx, self, lambda: "turn", lambda: None, self._changed,
                           busy=lambda: self.model.busy)
        self.move_btn = move
        layout = model_row(self.state, self.download_btn, self.cancel_btn, self.delete_btn, move)
        layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(layout)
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
        self.state.setText(f"{tr('断句模型')} · {state_text(self.model)}")
        show_buttons({self.download_btn: not have and not busy, self.cancel_btn: busy,
                      self.delete_btn: not busy and bool(model_move.files("turn")),
                      self.move_btn: not busy})
        show_place(self.state, turn_end.turn_dir(), "turn")


class ModelState(QLabel):
    """某个小模型的状态：装好了就不占地方，没装好才说一声。

    `wanted`：现在用不用得上；`name`：写在前面的模型名（中文原文）。
    """

    def __init__(self, model: SmallModel, wanted: Callable[[], bool], parent: QWidget,
                 name: str = "") -> None:
        super().__init__("", parent)
        self.model, self.wanted, self.name = model, wanted, name
        self.setProperty("role", "hint")
        self.setWordWrap(True)
        self.model.changed.connect(self.refresh)
        self.refresh()

    def switched(self, on: bool) -> None:
        if on and not self.model.installed():
            self.model.start()
        self.refresh()

    def refresh(self) -> None:
        state = state_text(self.model)
        self.setText(f"{tr(self.name)} · {state}" if self.name else state)
        self.setVisible(self.wanted() and not self.model.installed())


class OverlapState(ModelState):
    """「多人」标记和按方向分人用的模型。"""

    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__(small_models(ctx).overlap,
                         lambda: (ctx.settings.speaker_overlap_mark
                                  or ctx.settings.speaker_split_voices), parent, "多人说话模型")


class NameModelState(ModelState):
    """看名牌用的图像识别模型。删除、换位置在「屏幕翻译」页。"""

    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__(small_models(ctx).names, lambda: ctx.settings.spatial_read_name, parent,
                         "图像识别模型")


class TurnEndState(ModelState):
    """麦克风这边的断句模型。下载、删除、换位置在扬声器通道页。"""

    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__(small_models(ctx).turn, lambda: ctx.settings.caption_turn_end, parent)
