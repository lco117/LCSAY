"""「做成图片」弹窗共用的部分：预览、复制、保存。图只在本机生成。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ..context import AppContext
from ..widgets.controls import ToggleSwitch


class ImagePanel(QWidget):
    """子类在 `redraw` 里画好图交给 `put`；开关一动就重画。"""

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.image: QImage | None = None
        self.preview = QLabel(self)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setWordWrap(True)
        self.preview.setProperty("role", "hint")
        self.switches: dict[str, ToggleSwitch] = {}
        self.save_button = QPushButton(tr("保存图片"), self)
        self.save_button.setProperty("kind", "primary")
        self.save_button.clicked.connect(self.save)
        self.copy_button = QPushButton(tr("复制图片"), self)
        self.copy_button.clicked.connect(self.copy)

    # ---------- 右边那一列 ----------
    def add_switch(self, column: QVBoxLayout, key: str, label: str, on: bool) -> None:
        line = QHBoxLayout()
        text = QLabel(tr(label), self)
        text.setWordWrap(True)
        switch = ToggleSwitch(parent=self)
        switch.setChecked(on)
        switch.setAccessibleName(tr(label))
        switch.toggled.connect(lambda _on: self.redraw())
        line.addWidget(text, 1)
        line.addWidget(switch)
        column.addLayout(line)
        self.switches[key] = switch

    def add_foot(self, column: QVBoxLayout) -> None:
        note = QLabel(tr("只在本机生成，不会上传。发给别人之前，先看看图上有没有不想公开的内容。"),
                      self)
        note.setProperty("role", "hint")
        note.setWordWrap(True)
        column.addWidget(note)
        column.addStretch(1)
        for button in (self.save_button, self.copy_button):
            column.addWidget(button)

    # ---------- 图 ----------
    def redraw(self) -> None:
        raise NotImplementedError

    def file_name(self) -> str:
        raise NotImplementedError

    def fit(self, image: QImage, ratio: float) -> QImage:
        """缩成预览的大小：整张都看得见。"""
        return image.scaled(self.preview.size() * ratio, Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)

    def put(self, image: QImage) -> None:
        self.image = image
        ratio = self.preview.devicePixelRatioF()
        small = QPixmap.fromImage(self.fit(image, ratio))
        small.setDevicePixelRatio(ratio)
        self.preview.setPixmap(small)
        self.save_button.setEnabled(True)
        self.copy_button.setEnabled(True)

    def blank(self, text: str) -> None:
        self.image = None
        self.preview.setPixmap(QPixmap())
        self.preview.setText(text)
        self.save_button.setEnabled(False)
        self.copy_button.setEnabled(False)

    def copy(self) -> None:
        if self.image is not None:
            QApplication.clipboard().setImage(self.image)
            self.ctx.flash(tr("图片已复制，可以直接粘贴"))

    def save(self) -> None:
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        path, _ = QFileDialog.getSaveFileName(
            self, tr("保存图片"), str(Path(folder) / self.file_name()), "PNG (*.png)")
        if path:
            self.write(path)

    def write(self, path: str) -> bool:
        if self.image is None:
            return False
        if not path.lower().endswith(".png"):
            path += ".png"
        done = self.image.save(path)
        self.ctx.flash(tr("已保存：{path}", path=path) if done
                       else tr("保存失败：{err}", err=path))
        return done
