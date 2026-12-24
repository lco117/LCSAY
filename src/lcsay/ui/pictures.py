"""挑一张图片当背景：选文件、当场试读，读不出就说一声，不让人对着没变化的界面猜。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QImageReader
from PySide6.QtWidgets import QFileDialog, QWidget

from ..i18n import tr
from .context import AppContext

#: 能选的格式。png、bmp 是 QtGui 自带的，其余靠 Qt 插件：打包时要留着（packaging/qt_trim.py）
SUFFIXES = ("png", "jpg", "jpeg", "webp", "bmp")


def missing_formats() -> list[str]:
    """上面这些里 Qt 现在读不了的。打包冒烟时写进日志，scripts/smoke_launch.ps1 会查。"""
    have = {bytes(name.data()).decode() for name in QImageReader.supportedImageFormats()}
    return [suffix for suffix in SUFFIXES if suffix not in have]


def pick_image(ctx: AppContext, parent: QWidget, start: str = "") -> str:
    """选中的图片路径；取消了、或者这张读不出来，返回空串。"""
    kinds = " ".join(f"*.{suffix}" for suffix in SUFFIXES)
    path, _filter = QFileDialog.getOpenFileName(
        parent, tr("选择背景图片"), start, f"{tr('图片')} ({kinds})")
    if path and not QImageReader(path).canRead():
        ctx.flash(tr("这张图片打不开：{name}", name=Path(path).name))
        return ""
    return path
