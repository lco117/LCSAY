"""会话历史里多选：每句左边一个圈，点整行就选上；下面一条是对选中的几句能做的事。"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from ...i18n import tr
from ..theme import current_tokens

GUTTER = 34                     # 多选时每句往右让出这么宽，放那个圈
RING = 20


class PickCover(QWidget):
    """盖在一句话上：点哪儿都是选它，不会点到下面的头像、耳朵和字。"""

    #: 是不是按着 Shift 点的
    clicked = Signal(bool)

    def __init__(self, holder: QWidget) -> None:
        super().__init__(holder)
        self.setObjectName("PickCover")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(tr("选中这句"))
        self.on = False
        holder.installEventFilter(self)
        self.setGeometry(holder.rect())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        holder = self.parentWidget()
        if holder is not None and watched is holder and event.type() == QEvent.Type.Resize:
            self.setGeometry(holder.rect())
        return False

    def set_on(self, on: bool) -> None:
        self.on = on
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.on:
            tint = QColor(t.accent)
            tint.setAlphaF(0.14)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tint)
            painter.drawRoundedRect(QRectF(self.rect()), 10, 10)
        ring = QRectF(6, (self.height() - RING) / 2, RING, RING)
        painter.setPen(QPen(QColor(t.accent if self.on else t.dim), 1.6))
        painter.setBrush(QColor(t.accent) if self.on else Qt.BrushStyle.NoBrush)
        painter.drawEllipse(ring)
        if self.on:
            painter.setPen(QPen(QColor(t.accent_fg), 2.0, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            x, y = ring.x(), ring.y()
            painter.drawPolyline([QPointF(x + 5.5, y + 10.5), QPointF(x + 8.8, y + 13.8),
                                  QPointF(x + 14.5, y + 7)])
        painter.end()


def sync_covers(rows: Mapping[int, QWidget], picked: set[int] | None,
                toggle: Callable[[int, bool], None]) -> None:
    """`picked` 是 None 就收起所有的圈。"""
    for number, holder in rows.items():
        cover = holder.findChild(PickCover, "PickCover",
                                 Qt.FindChildOption.FindDirectChildrenOnly)
        layout = holder.layout()
        if picked is None:
            if isinstance(cover, PickCover):
                cover.setObjectName("")         # 真正删掉前又开始多选，别找到它
                cover.hide()
                cover.deleteLater()
                if layout is not None:
                    layout.setContentsMargins(0, 0, 0, 0)
            continue
        if not isinstance(cover, PickCover):
            if layout is not None:
                layout.setContentsMargins(GUTTER, 0, 0, 0)
            cover = PickCover(holder)
            cover.clicked.connect(lambda through, n=number: toggle(n, through))
        cover.set_on(number in picked)
        cover.raise_()
        cover.show()


class PickBar(QFrame):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("ChatHead")
        row = QHBoxLayout(self)
        row.setContentsMargins(18, 8, 14, 8)
        row.setSpacing(8)
        self.count = QLabel("", self)
        row.addWidget(self.count)
        hint = QLabel(tr("按住 Shift 点，可以选中一整段"), self)
        hint.setProperty("role", "hint")
        row.addWidget(hint, 1)
        self.image = QPushButton(tr("做成图片…"), self)
        self.image.setProperty("kind", "primary")
        self.copy = QPushButton(tr("复制"), self)
        self.star = QPushButton(tr("加星标"), self)
        self.done = QPushButton(tr("取消"), self)
        for button in (self.image, self.copy, self.star, self.done):
            row.addWidget(button)
        self.hide()

    def show_count(self, count: int | None, most: int) -> None:
        """`count` 是 None 就收起；做成图片一次最多 `most` 句。"""
        self.setVisible(count is not None)
        if count is None:
            return
        self.count.setText(tr("已选 {n} 句", n=count))
        self.image.setEnabled(0 < count <= most)
        self.image.setToolTip(tr("一张图最多放 {n} 句", n=most) if count > most else "")
        self.copy.setEnabled(count > 0)
        self.star.setEnabled(count > 0)
