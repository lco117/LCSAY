"""历史页几个视图共用的小控件与格式化。"""

from __future__ import annotations

import time
from collections.abc import Sequence

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPainterPath
from PySide6.QtWidgets import QFrame, QLabel, QLayout, QSizePolicy, QToolButton, QWidget

from ...i18n import tr
from .. import icons
from ..theme import current_tokens

icons.PATHS.setdefault("back", "M15 5l-7 7 7 7")
icons.PATHS.setdefault("play", "M8 5v14l11-7z")
icons.PATHS.setdefault("stop", "M7 7h10v10H7z")
icons.PATHS.setdefault("pause", "M9 5v14M15 5v14")
icons.PATHS.setdefault(
    "ear", "M6 8.5a6 6 0 0 1 12 0c0 3-3 3.8-3.6 6.4-.4 2.6-1.8 4.1-3.9 4.1"
           "A2.5 2.5 0 0 1 8 16.5M9.5 8.5a2.5 2.5 0 0 1 5 0c0 1.5-1.5 2-2 3")
icons.PATHS.setdefault("speaker_off", "M11 5 6 9H3v6h3l5 4zM16 9.5l5 5M21 9.5l-5 5")
icons.PATHS.setdefault(
    "people", "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM2.5 20a6.5 6.5 0 0 1 13 0"
              "M16 4.3a3.5 3.5 0 0 1 0 6.4M18 14.2a6.5 6.5 0 0 1 3.5 5.8")
icons.PATHS.setdefault("edit", "M4 20h4L19 9l-4-4L4 16zM14 6l4 4")
icons.PATHS.setdefault("more", "M5 12h.01M12 12h.01M19 12h.01")


def clock(ts: float, seconds: bool = True) -> str:
    return time.strftime("%H:%M:%S" if seconds else "%H:%M", time.localtime(ts))


def day_label(ts: float, now: float | None = None) -> str:
    now = time.time() if now is None else now
    day = time.strftime("%Y-%m-%d", time.localtime(ts))
    if day == time.strftime("%Y-%m-%d", time.localtime(now)):
        return tr("今天")
    if day == time.strftime("%Y-%m-%d", time.localtime(now - 86400)):
        return tr("昨天")
    return day


def duration_label(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return tr("不到 1 分钟")
    if minutes < 60:
        return tr("{m} 分钟", m=minutes)
    return tr("{h} 小时 {m} 分", h=minutes // 60, m=minutes % 60)


def size_label(size: float) -> str:
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.2f} GB"
    return f"{size / 1024 ** 2:.1f} MB"


def guess_languages(texts: Sequence[str], limit: int = 3) -> list[str]:
    """按文字种类粗分这场出现过哪些语言（识别结果不带语言标记）。多的在前。"""
    counts: dict[str, int] = {}
    for text in texts:
        if any("぀" <= ch <= "ヿ" for ch in text):
            code = "ja"
        elif any("가" <= ch <= "힣" for ch in text):
            code = "ko"
        elif any("Ѐ" <= ch <= "ӿ" for ch in text):
            code = "ru"
        elif any("一" <= ch <= "鿿" for ch in text):
            code = "zh"
        elif any(ch.isascii() and ch.isalpha() for ch in text):
            code = "en"
        else:
            continue
        counts[code] = counts.get(code, 0) + 1
    return sorted(counts, key=lambda c: -counts[c])[:limit]


def clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            break
        widget, child = item.widget(), item.layout()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
        elif child is not None:
            clear_layout(child)


def text_label(text: str, role: str = "", parent: QWidget | None = None,
               wrap: bool = False) -> QLabel:
    """显示识别出来的文字：永远按纯文本，别人嘴里的尖括号不能变成富文本。"""
    label = QLabel(parent)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    if role:
        label.setProperty("role", role)
    if wrap:
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        label.setMinimumWidth(80)
    return label


def icon_button(name: str, tip: str, parent: QWidget | None = None) -> QToolButton:
    button = QToolButton(parent)
    button.setAutoRaise(True)
    button.setFixedSize(28, 28)
    button.setToolTip(tip)
    button.setAccessibleName(tip)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setIcon(icons.icon(name, current_tokens().dim, 16))
    return button


def restyle(widget: QWidget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


class ScrollBody(QWidget):
    """滚动区里装换行文字的容器。

    默认的最小高度是按最窄宽度换行算出来的，滚动区照着撑，底下会多出一大截空白。
    不报最小高度，滚动区就改按实际宽度问 `heightForWidth`。
    """

    def minimumSizeHint(self) -> QSize:
        return QSize(super().minimumSizeHint().width(), 0)


class ClickFrame(QFrame):
    clicked = Signal()

    def __init__(self, role: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", role)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
                event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


def avatar_text(name: str) -> str:
    return name[-1:] or "?"


class Avatar(QWidget):
    #: 只有 `set_clickable` 过的头像会发
    clicked = Signal()
    _clickable = False

    def set_clickable(self, tip: str) -> None:
        self._clickable = True
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if (self._clickable and event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def __init__(self, letter: str, color: str, size: int = 30,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.letter, self.color = letter, color
        self.setFixedSize(size, size)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.color))
        painter.drawEllipse(self.rect())
        font = QFont(self.font())
        font.setPixelSize(max(10, self.height() * 2 // 5))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#071018"))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.letter)
        painter.end()


class ShareBar(QWidget):
    """各人发言占比条。`parts`：[(权重, 颜色)]。"""

    def __init__(self, parts: Sequence[tuple[float, str]],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.parts = [(max(0.0, w), c) for w, c in parts]
        self.setFixedHeight(6)

    def paintEvent(self, _event) -> None:
        total = sum(weight for weight, _color in self.parts)
        if total <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), 3, 3)
        painter.setClipPath(clip)
        x = 0.0
        for weight, color in self.parts:
            width = self.width() * weight / total
            painter.fillRect(QRectF(x, 0, width + 0.5, self.height()), QColor(color))
            x += width
        painter.end()
