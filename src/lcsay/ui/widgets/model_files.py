"""各个模型卡共用的两样东西：「删除模型」按钮和模型位置那一行。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from ...i18n import tr
from ..context import AppContext


def delete_button(ctx: AppContext, parent: QWidget, remove: Callable[[], None],
                  after: Callable[[], None], note: str = "",
                  text: str = "删除模型") -> QPushButton:
    """点了先确认，再删。`note`：这个模型特有的后果（中文原文）。"""
    button = QPushButton(tr(text), parent)
    button.setObjectName("DeleteModel")

    def done(yes: object) -> None:
        if not yes:
            return
        try:
            remove()
        except OSError as exc:
            ctx.flash(tr("删除失败：{err}", err=str(exc)[:120]))
        else:
            ctx.flash(tr("已删除，需要时可以重新下载"))
        after()

    def ask() -> None:
        if ctx.host is None:
            return
        message = tr("会从硬盘上删掉这些文件，之后可以重新下载。")
        if note:
            message += "\n" + tr(note)
        ctx.host.choice(text + "？", message, [("删除", True, "danger"), ("取消", False, "")],
                        on_done=done)

    button.clicked.connect(ask)
    return button


def path_label(parent: QWidget) -> QLabel:
    label = QLabel("", parent)
    label.setProperty("role", "hint")
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def show_path(label: QLabel, path: object) -> None:
    """只换文字；这一行露不露由所在页面决定。"""
    label.setText(tr("位置：{path}", path=str(path)) if path else "")
