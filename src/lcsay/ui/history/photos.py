"""聊天记录里的 VRChat 照片：像我发出来的消息一样靠右、带头像，点开看原图。

缩略图在后台读，滚到看得见时才读；读好的留在内存里，重画不用再读。
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRectF, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QMenu, QSizePolicy, QWidget

from ...i18n import tr
from ...vrchat_photos import Photo
from ..speaker_names import ME_COLOR
from ..theme import current_tokens
from .common import Avatar, clock, text_label

log = logging.getLogger("ui.history")

THUMB_H = 126                   # 缩略图统一这么高，宽按照片比例
THUMB_MAX_W = 240
GAP = 8
FACE = 30                       # 头像和我说的话那边一样大
HEAD_GAP = 3
SHARE = 0.7                     # 和气泡一样，最多占这么宽
KEEP_BYTES = 48 << 20           # 缩略图最多占这么多内存
RADIUS = 8


class _Load(QRunnable):
    def __init__(self, album: Album, path: Path, size: QSize) -> None:
        super().__init__()
        self.album, self.path, self.size = album, path, size

    def run(self) -> None:
        reader = QImageReader(str(self.path))
        reader.setScaledSize(self.size)
        image = reader.read()
        if image.isNull():
            log.info("照片读不出来：%s", reader.errorString())
        try:
            self.album.loaded.emit(self.path, image)
        except RuntimeError:                            # 窗口已经关了
            pass


class Album(QObject):
    """缩略图的缓存和后台读取。"""

    loaded = Signal(object, QImage)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)                 # 一张 2K 图要解几十毫秒，别占满 CPU
        self._ready: OrderedDict[Path, QImage] = OrderedDict()
        self._size = 0
        self._waiting: set[Path] = set()
        self.loaded.connect(self._store)

    def get(self, path: Path, size: QSize) -> QImage | None:
        """读好的缩略图；没读过就排队去读，读好发 `loaded`。读不出来的是一张空图。"""
        image = self._ready.get(path)
        if image is not None:
            self._ready.move_to_end(path)
            return image
        if path not in self._waiting:
            self._waiting.add(path)
            self._pool.start(_Load(self, path, size))
        return None

    def _store(self, path: Path, image: QImage) -> None:
        self._waiting.discard(path)
        old = self._ready.pop(path, None)               # 换场时正在读的那张，之后又读了一遍
        self._size -= old.sizeInBytes() if old is not None else 0
        self._ready[path] = image
        self._size += image.sizeInBytes()
        while self._size > KEEP_BYTES and len(self._ready) > 1:
            _old, dropped = self._ready.popitem(last=False)
            self._size -= dropped.sizeInBytes()

    def forget_waiting(self) -> None:
        """换了一场：上一场还没轮到的不读了。"""
        self._pool.clear()
        self._waiting.clear()


class Thumb(QAbstractButton):
    def __init__(self, album: Album, photo: Photo, parent: QWidget) -> None:
        super().__init__(parent)
        self.album, self.photo = album, photo
        width = min(THUMB_MAX_W, max(48, round(THUMB_H * photo.width / photo.height)))
        self.setFixedSize(width, THUMB_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        name = f"{tr('照片')} {clock(photo.ts)}"
        self.setAccessibleName(name)
        self.setToolTip(name)
        album.loaded.connect(self._on_loaded)

    def _on_loaded(self, path: Path, _image: QImage) -> None:
        if path == self.photo.path:
            self.update()

    def paintEvent(self, _event) -> None:
        tokens = current_tokens()
        area = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        shape = QPainterPath()
        shape.addRoundedRect(area, RADIUS, RADIUS)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        # 铺满：照片比框宽的（全景）裁掉两边
        scale = max(self.width() / self.photo.width, self.height() / self.photo.height)
        whole = QSize(round(self.photo.width * scale), round(self.photo.height * scale))
        image = self.album.get(self.photo.path, whole * self.devicePixelRatioF())
        painter.fillPath(shape, QColor(tokens.hover))
        if image is not None and not image.isNull():
            painter.setClipPath(shape)
            painter.drawImage(QRectF((self.width() - whole.width()) / 2,
                                     (self.height() - whole.height()) / 2,
                                     whole.width(), whole.height()), image)
            painter.setClipping(False)
        lit = self.underMouse() or self.hasFocus()
        painter.setPen(QPen(QColor(tokens.accent if lit else tokens.border), 1.6 if lit else 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(shape)

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.update()


class PhotoRow(QWidget):
    """连着拍的几张当成我发的一条消息：靠右，右边是头像，上面写名字、时刻和张数。"""

    def __init__(self, album: Album, photos: Sequence[Photo], open_path: Callable[[Path], None],
                 jump: Callable[[float], None] | None, parent: QWidget,
                 me: tuple[str, str, str] = ("", "", ME_COLOR)) -> None:
        """`me`：我的（称呼, 头像里的字, 颜色）。"""
        super().__init__(parent)
        self._open, self._jump = open_path, jump
        policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        name, letter, color = me
        self.face = Avatar(letter, color, FACE, self)
        self.name = text_label(name, "dim", self)
        self.name.setStyleSheet(f"color: {color}; background: transparent;")
        when = clock(photos[0].ts)
        note = self.note = QLabel(f"{when} · {tr('拍了 {n} 张照片', n=len(photos))}", self)
        note.setProperty("role", "dim")
        self.thumbs = [Thumb(album, photo, self) for photo in photos]
        for thumb in self.thumbs:
            thumb.clicked.connect(lambda _c=False, path=thumb.photo.path: self._open(path))
            thumb.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            thumb.customContextMenuRequested.connect(partial(self._menu, thumb))

    def _rows(self, width: int) -> list[list[Thumb]]:
        """一行放不下就换行。"""
        rows: list[list[Thumb]] = [[]]
        used = 0
        for thumb in self.thumbs:
            if rows[-1] and used + GAP + thumb.width() > width:
                rows.append([])
                used = 0
            used += thumb.width() + (GAP if rows[-1] else 0)
            rows[-1].append(thumb)
        return rows

    def _room(self, width: int) -> int:
        """照片能占多宽：和我说的气泡一样，左边留空，右边让出头像。"""
        inside = width - FACE - GAP
        return min(inside, max(THUMB_MAX_W, round(inside * SHARE)))

    def _head(self) -> int:
        return max(self.note.sizeHint().height(), self.name.sizeHint().height()) + HEAD_GAP

    def heightForWidth(self, width: int) -> int:
        rows = len(self._rows(self._room(width)))
        return max(FACE, self._head() + rows * (THUMB_H + GAP) - GAP)

    def sizeHint(self) -> QSize:
        width = max(self.width(), THUMB_MAX_W + FACE + GAP)
        return QSize(width, self.heightForWidth(width))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.face.move(self.width() - FACE, 0)
        right = self.width() - FACE - GAP
        note, name = self.note.sizeHint(), self.name.sizeHint()
        self.note.setGeometry(right - note.width(), 0, note.width(), note.height())
        self.name.setGeometry(right - note.width() - GAP - name.width(), 0,
                              name.width(), name.height())
        top = self._head()
        for row in self._rows(self._room(self.width())):
            left = right - sum(t.width() + GAP for t in row) + GAP
            for thumb in row:
                thumb.move(left, top)
                left += thumb.width() + GAP
            top += THUMB_H + GAP

    def _menu(self, thumb: Thumb, at: QPoint) -> None:
        path = thumb.photo.path
        menu = QMenu(thumb)
        menu.addAction(tr("打开照片")).triggered.connect(lambda: self._open(path))
        menu.addAction(tr("复制照片")).triggered.connect(lambda: self._copy(path))
        menu.addAction(tr("打开所在文件夹")).triggered.connect(lambda: self._open(path.parent))
        jump = self._jump
        if jump is not None:
            menu.addSeparator()
            menu.addAction(tr("看那时候聊了什么")).triggered.connect(lambda: jump(thumb.photo.ts))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(thumb.mapToGlobal(at))

    @staticmethod
    def _copy(path: Path) -> None:
        image = QImage(str(path))
        if not image.isNull():
            QApplication.clipboard().setImage(image)
