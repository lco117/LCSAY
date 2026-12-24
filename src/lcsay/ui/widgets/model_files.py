"""各个模型卡共用的东西：「删除模型」「更改位置」按钮和模型位置那一行。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QProgressDialog,
    QPushButton,
    QWidget,
)

from ... import model_move
from ...i18n import tr
from ..context import AppContext

log = logging.getLogger("model_files")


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


def move_button(ctx: AppContext, parent: QWidget, key: Callable[[], str],
                release: Callable[[], object], after: Callable[[], object],
                busy: Callable[[], bool] = lambda: False,
                model: Callable[[], str] = lambda: "0.6b") -> QPushButton:
    """把这个模型搬到别的文件夹。`release`：搬之前先从内存里卸掉。
    `model`：在用的是哪个大小的 Qwen3-ASR（只有它会用到别处的文件）。"""
    button = QPushButton(tr("更改位置…"), parent)
    button.setObjectName("MoveModel")

    def ask() -> None:
        if ctx.host is None:
            return
        if busy():
            ctx.flash(tr("正在忙别的，请稍等"))
            return
        which = key()
        choices = [("选择文件夹…", "pick", "primary"), ("取消", "", "")]
        external = model_move.outside(which, model())
        if external is not None:
            message = tr("现在用的文件：{path}", path=str(external)) + "\n\n" + tr(
                "它不在软件自己的模型文件夹里（别的程序下载的，或以前留下的）。选一个文件夹，会复制一份到它下面对应的子文件夹里，原文件不删。正在用的模型会先卸掉。复制到软件目录之外的文件，卸载软件时不会一起删。")
        else:
            if model_move.is_custom(which):
                choices.insert(1, ("搬回默认位置", "back", ""))
            message = tr("现在的位置：{path}", path=str(model_move.folder(which))) + "\n\n" + tr(
                "选一个文件夹，模型会搬到它下面对应的子文件夹里。正在用的模型会先卸掉。搬到软件目录之外的文件，卸载软件时不会一起删。移动硬盘没插时会显示未下载。")
        ctx.host.choice(tr("更改模型位置"), message, choices, on_done=lambda v: pick(which, v))

    def pick(which: str, value: object) -> None:
        if not value:
            return
        chosen: Path | None = None
        if value == "pick":
            text = QFileDialog.getExistingDirectory(parent.window(), tr("选择文件夹…"))
            if not text:
                return
            chosen = Path(text)
        run(which, chosen)

    def run(which: str, chosen: Path | None) -> None:
        release()
        cancel = threading.Event()
        state: dict = {"percent": 0}
        size = model()
        doing = "正在移动模型…" if model_move.outside(which, size) is None else "正在复制模型…"
        dialog = QProgressDialog(tr(doing), tr("取消"), 0, 100, parent.window())
        dialog.setWindowTitle(tr("更改模型位置"))
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.canceled.connect(cancel.set)

        def progress(done: int, total: int) -> None:
            state["percent"] = done * 100 // max(total, 1)

        def work() -> None:
            try:
                state["result"] = model_move.move(which, chosen, progress, cancel, size)
            except model_move.MoveCanceled:
                state["canceled"] = True
            except Exception as exc:  # noqa: BLE001
                log.warning("移动模型失败：%s", exc)
                state["error"] = str(exc)

        thread = threading.Thread(target=work, name="model-move", daemon=True)
        timer = QTimer(parent)

        def poll() -> None:
            if thread.is_alive():
                if not cancel.is_set():
                    dialog.setValue(min(int(state["percent"]), 99))
                return
            timer.stop()
            timer.deleteLater()
            dialog.canceled.disconnect(cancel.set)
            dialog.close()
            dialog.deleteLater()
            button.setEnabled(True)
            release()                        # 搬的途中可能又被加载了
            if "error" in state:
                ctx.flash(tr("移动失败，原位置没动：{err}", err=state["error"][:120]))
            elif state.get("canceled"):
                ctx.flash(tr("已取消，模型还在原来的位置"))
            elif state["result"].leftover:
                ctx.flash(tr("已搬好；原位置有文件删不掉，重启软件后可以手动删"))
            elif state["result"].copied:
                ctx.flash(tr("已复制过去；原来那份还留着"))
            else:
                ctx.flash(tr("模型位置已更改"))
            after()

        button.setEnabled(False)
        timer.timeout.connect(poll)
        thread.start()
        timer.start(100)
        dialog.show()

    button.clicked.connect(ask)
    return button


def path_label(parent: QWidget) -> QLabel:
    label = QLabel("", parent)
    label.setProperty("role", "hint")
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def path_row(parent: QWidget, label: QLabel, button: QPushButton) -> QWidget:
    """位置那一行：路径占满，「更改位置」靠右（放按钮排里的话德语、俄语会撑破页面）。"""
    holder = QWidget(parent)
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.addWidget(label, 1)
    row.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
    return holder


def model_row(state: QLabel, *buttons: QPushButton) -> QHBoxLayout:
    """小模型只占一行：状态在左，按钮靠右。"""
    state.setWordWrap(True)                     # 德语、俄语长，让它折行，别把按钮挤出去
    row = QHBoxLayout()
    row.setSpacing(8)
    row.addWidget(state, 1)
    for button in buttons:
        row.addWidget(button)
    return row


def show_buttons(wanted: Mapping[QPushButton, bool]) -> None:
    """现在用不上的按钮收起来，不灰着占地方。"""
    for button, on in wanted.items():
        button.setEnabled(on)
        button.setVisible(on)


def show_place(state: QLabel, path: object, key: str) -> None:
    """模型放在哪：鼠标放到状态上看；指定过的文件夹不见了才写出来。"""
    text = tr("位置：{path}", path=str(path)) if path else ""
    if model_move.is_custom(key) and not model_move.folder(key).is_dir():
        text = tr("模型文件夹不在：{path}（移动盘没插上？）", path=str(model_move.folder(key)))
        state.setText(f"{state.text()} · {text}")
    state.setToolTip(text)


def show_path(label: QLabel, path: object, key: str = "") -> None:
    """只换文字；这一行露不露由所在页面决定。`key`：指定过位置、文件夹又不见了要说一声。"""
    text = tr("位置：{path}", path=str(path)) if path else ""
    if key and model_move.is_custom(key) and not model_move.folder(key).is_dir():
        text = tr("模型文件夹不在：{path}（移动盘没插上？）", path=str(model_move.folder(key)))
    label.setText(text)
