"""主窗口的背景：纯色，或一张图片 + 一层主题底色。铺整个窗口或只铺内容区。"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from ..theme import current_tokens


def cover_rect(image_w: int, image_h: int, w: int, h: int) -> QRectF:
    """图片按「铺满、居中、不变形」放进 w×h 时在图片上的取景框。"""
    if image_w <= 0 or image_h <= 0 or w <= 0 or h <= 0:
        return QRectF(0, 0, max(1, image_w), max(1, image_h))
    scale = max(w / image_w, h / image_h)
    view_w, view_h = w / scale, h / scale
    return QRectF((image_w - view_w) / 2, (image_h - view_h) / 2, view_w, view_h)


class WallpaperContent(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pixmap: QPixmap | None = None
        self._path = ""
        self._dim = 85
        self._passthrough = False       # 图由外面更大的一层画了，这一层什么都不画

    def set_wallpaper(self, path: str, dim: int, passthrough: bool = False) -> bool:
        """返回有没有成功用上这张图（读不出来就退回纯色）。"""
        self._dim = int(dim)
        self._passthrough = bool(passthrough)
        if path != self._path:
            self._path = path
            pixmap = QPixmap(path) if path else QPixmap()
            self._pixmap = None if pixmap.isNull() else pixmap
        self.update()
        return self._pixmap is not None

    def paintEvent(self, _event) -> None:
        if self._passthrough:
            return
        painter = QPainter(self)
        bg = QColor(current_tokens().bg)
        if self._pixmap is None:
            painter.fillRect(self.rect(), bg)
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        source = cover_rect(self._pixmap.width(), self._pixmap.height(),
                            self.width(), self.height())
        painter.drawPixmap(QRectF(self.rect()), self._pixmap, source)
        bg.setAlpha(round(255 * self._dim / 100))
        painter.fillRect(self.rect(), bg)
        _ = Qt  # 保持导入用途清晰
