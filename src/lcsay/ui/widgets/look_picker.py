"""一排现成的字幕样式：每个按钮上用真正的字幕画法画出小样。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QSizePolicy, QWidget

from ...i18n import tr
from ...settings import Settings
from ...speakers import COLORS
from ...subtitle_looks import LOOKS, Look
from ..subtitle_paint import Entry, SubtitleStyle, layout, paint_block
from ..theme import Tokens

CARD = QSize(92, 58)
LABEL_H = 20
SAMPLE_SIZE = 17


class LookButton(QAbstractButton):
    def __init__(self, look: Look, tokens: Callable[[], Tokens], parent: QWidget) -> None:
        super().__init__(parent)
        self.look = look
        self._tokens = tokens
        self.setText(tr(look.label))
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        settings = Settings()
        settings.assign(look.values)
        full = SubtitleStyle.from_settings(settings)
        # 小样的字比真的小，描边、圆角按同样的比例缩
        shrink = SAMPLE_SIZE / 28
        self._style = replace(full, size=SAMPLE_SIZE, outline=round(full.outline * shrink),
                              radius=round(full.radius * shrink))

    def sizeHint(self) -> QSize:
        return QSize(CARD.width(), CARD.height() + LABEL_H)

    def paintEvent(self, _event) -> None:
        t = self._tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = QRectF(1, 1, CARD.width() - 2, CARD.height() - 2)
        clip = QPainterPath()
        clip.addRoundedRect(card, 8, 8)
        painter.save()
        painter.setClipPath(clip)
        scene = QLinearGradient(card.topLeft(), card.bottomLeft())     # 有明有暗，看得出透不透
        scene.setColorAt(0.0, QColor("#8fb7d8"))
        scene.setColorAt(0.55, QColor("#b9a894"))
        scene.setColorAt(1.0, QColor("#4d5a48"))
        painter.fillRect(card, scene)
        said = tr("你好")
        sample = Entry(said, "Hello" if said != "Hello" else "こんにちは", color=COLORS[0])
        for block, rect in layout([sample], CARD.width(), 0.0, self._style):
            spot = rect.translated(0.0, (CARD.height() - rect.height()) / 2 - rect.top())
            paint_block(painter, block, spot, self._style)
        painter.restore()
        picked = self.isChecked()
        strong = picked or self.hasFocus() or self.underMouse()
        painter.setPen(QPen(QColor(t.accent if strong else t.border), 2 if picked else 1))
        painter.drawRoundedRect(card, 8, 8)
        painter.setPen(QColor(t.text if picked else t.dim))
        font = painter.font()
        font.setPixelSize(12)
        painter.setFont(font)
        label = painter.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                                 self.width())
        painter.drawText(QRectF(0, CARD.height(), self.width(), LABEL_H),
                         Qt.AlignmentFlag.AlignCenter, label)
        painter.end()

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)


class LookPicker(QWidget):
    picked = Signal(object)                 # 这一套的 {设置: 值}

    def __init__(self, tokens: Callable[[], Tokens], parent: QWidget) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.buttons: dict[str, LookButton] = {}
        for look in LOOKS:
            button = LookButton(look, tokens, self)
            button.clicked.connect(lambda _c=False, one=look: self.picked.emit(one.values))
            self.buttons[look.id] = button
            row.addWidget(button)
        row.addStretch(1)

    def show_current(self, ident: str) -> None:
        for key, button in self.buttons.items():
            button.setChecked(key == ident)
