"""会话导出 / 导入的界面：导出选项对话框与文件选择。真正的活在 `Hub` 的后台线程里干。"""

from __future__ import annotations

import time

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from ... import history_io
from ...i18n import tr
from .hub import Hub


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


class ExportDialog(QDialog):
    """范围（本场 / 全部）和是否带录音，并显示预估体积。"""

    def __init__(self, hub: Hub, preset: list[str] | None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub = hub
        self.setWindowTitle(tr("导出会话"))
        column = QVBoxLayout(self)
        self.one = QRadioButton(tr("只导出这一场") if preset is not None and len(preset) == 1
                                else tr("导出所选 {n} 场", n=len(preset or [])), self)
        self.every = QRadioButton(tr("导出全部会话"), self)
        column.addWidget(self.one)
        column.addWidget(self.every)
        self.one.setVisible(preset is not None)
        (self.one if preset is not None else self.every).setChecked(True)
        self.audio = QCheckBox(tr("同时导出录音"), self)
        column.addWidget(self.audio)
        hint = QLabel(tr("说话人只带名字，声纹不会导出。"), self)
        hint.setProperty("role", "dim")
        column.addWidget(hint)
        self.estimate = QLabel("", self)
        column.addWidget(self.estimate)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton(tr("取消"), self)
        ok = QPushButton(tr("导出…"), self)
        ok.setDefault(True)
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        column.addLayout(row)
        self._preset = preset
        for box in (self.one, self.every, self.audio):
            box.toggled.connect(self._update)
        self._update()

    def sids(self) -> list[str] | None:
        """`None` = 全部。"""
        return list(self._preset) if self.one.isChecked() and self._preset else None

    def _update(self) -> None:
        store = self.hub.store
        if store is None:
            return
        size = history_io.estimate_size(store, self.sids(), self.audio.isChecked())
        self.estimate.setText(tr("预估体积约 {size}", size=human_size(size)))


def ask_export(hub: Hub, parent: QWidget, sids: list[str] | None = None) -> None:
    """`sids` 是预先选好的会话（右键某场、多选）；`None` 表示只能导出全部。"""
    store = hub.store
    if store is None:
        return
    dialog = ExportDialog(hub, sids, parent)
    if not dialog.exec():
        return
    chosen = dialog.sids()
    sids = chosen if chosen is not None else [s["id"] for s in store.sessions(detail=False)]
    if not sids:
        hub.ctx.flash(tr("还没有会话可以导出"))
        return
    default = f"lcsay-history-{time.strftime('%Y%m%d-%H%M%S')}{history_io.SUFFIX}"
    path, _ = QFileDialog.getSaveFileName(
        parent, tr("导出会话"), default, f"{tr('会话导出包')} (*.zip)")
    if not path:
        return
    if not path.lower().endswith(".zip"):
        path += history_io.SUFFIX
    hub.export_sessions(sids, path, dialog.audio.isChecked())


def ask_import(hub: Hub, parent: QWidget) -> None:
    path, _ = QFileDialog.getOpenFileName(
        parent, tr("导入会话"), "", f"{tr('会话导出包')} (*.zip)")
    if path:
        hub.import_package(path)
