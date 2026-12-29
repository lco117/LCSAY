"""桌宠的两个小窗口：本体（能点、能拖、能摸）和头顶的气泡（鼠标穿透）。

两个都不抢焦点：点它的时候游戏里的输入不会断。
"""

from __future__ import annotations

import time

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QScreen,
)
from PySide6.QtWidgets import QWidget

from ...board import MAX_CHARS
from ...pet_brain import Pose
from ..screens import ScreenKeeper
from ..widgets.chatbox import (
    BUBBLE_BG,
    BUBBLE_EDGE,
    FADED,
    FONT_SIZES,
    MAX_BUBBLE_W,
    PAD_X,
    RADIUS,
    TEXT,
)
from . import art

#: 宽度占所在屏幕高度的几分之几：分辨率、缩放不同的屏幕上看起来一样大
SIZES = {"small": 0.09, "medium": 0.14, "large": 0.21}
MIN_W = 80
#: 摸头：这么久内左右来回这么多次
STROKE_WINDOW_S = 1.3
STROKE_TURNS = 3
STROKE_MIN_PX = 6
DRAG_PX = 5

_FLAGS = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
          | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)


def size_for(name: str, screen_height: int) -> tuple[int, int]:
    width = max(MIN_W, round(screen_height * SIZES.get(name, SIZES["medium"])))
    return width, round(width * art.CANVAS.height() / art.CANVAS.width())


def _prepare(widget: QWidget) -> None:
    widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    ScreenKeeper(widget)


class StrokeDetector:
    """鼠标在头上左右来回蹭就算在摸它。"""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._anchor: int | None = None
        self._direction = 0
        self._turns: list[float] = []

    def move(self, x: int, now: float) -> bool:
        if self._anchor is None:
            self._anchor = x
            return False
        delta = x - self._anchor
        if abs(delta) < STROKE_MIN_PX:
            return False
        self._anchor = x
        direction = 1 if delta > 0 else -1
        if self._direction and direction != self._direction:
            self._turns = [t for t in self._turns if now - t <= STROKE_WINDOW_S] + [now]
        self._direction = direction
        if len(self._turns) >= STROKE_TURNS:
            self._turns = []
            return True
        return False


class PetWindow(QWidget):
    clicked = Signal()
    double_clicked = Signal()
    petted = Signal()
    drag_started = Signal()
    dragged = Signal(int, int)          # 窗口应该到的左上角
    drag_finished = Signal()
    menu_requested = Signal(QPoint)

    def __init__(self, size: str = "medium") -> None:
        super().__init__(None, _FLAGS)
        _prepare(self)
        self.setWindowTitle("LCSAY pet")
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.pose = Pose()
        self._press: QPoint | None = None
        self._grab = QPoint()
        self._dragging = False
        self._stroke = StrokeDetector()
        self.set_size(size)

    def set_size(self, name: str, screen: QScreen | None = None) -> None:
        screen = screen or QGuiApplication.primaryScreen()
        height = screen.availableGeometry().height() if screen is not None else 1040
        self.setFixedSize(*size_for(name, height))

    def set_pose(self, pose: Pose) -> None:
        if pose != self.pose:
            self.pose = pose
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        art.draw(painter, QRectF(self.rect()), self.pose)
        painter.end()

    # ---------- 鼠标 ----------
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.menu_requested.emit(event.globalPosition().toPoint())
        elif event.button() == Qt.MouseButton.LeftButton:
            self._press = event.globalPosition().toPoint()
            self._grab = self._press - self.pos()
            self._dragging = False

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        here = event.globalPosition().toPoint()
        if self._press is None:
            if event.position().y() < self.height() * 0.55:
                if self._stroke.move(here.x(), time.monotonic()):
                    self.petted.emit()
            else:
                self._stroke.reset()
            return
        if not self._dragging and (here - self._press).manhattanLength() >= DRAG_PX:
            self._dragging = True
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.drag_started.emit()
        if self._dragging:
            target = here - self._grab
            self.dragged.emit(target.x(), target.y())

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        dragged, self._press, self._dragging = self._dragging, None, False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        if dragged:
            self.drag_finished.emit()
        else:
            self.clicked.emit()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()

    def leaveEvent(self, _event) -> None:
        self._stroke.reset()


class PetBubble(QWidget):
    """头顶的话泡：和首页的聊天气泡同一套样式（深底、细边、白字居中），不带色条之类的装饰。

    内容和发给 VRChat 的一样长（最多 144 个字、9 行）就全都显示，气泡跟着变高，不裁字。
    """

    PAD = 12
    TAIL = 8
    TEXT_PX = 15
    #: 字比首页预览小，宽度按同样的比例缩，每行放得下的字数就一样，换行的地方也一样
    MAX_WIDTH = (MAX_BUBBLE_W - 2 * PAD_X) * TEXT_PX // FONT_SIZES[0] + 2 * PAD
    SUB_PX = 12
    SUB_LINES = 3

    def __init__(self) -> None:
        super().__init__(None, _FLAGS | Qt.WindowType.WindowTransparentForInput)
        _prepare(self)
        self.text = self.sub = ""
        self.channel = "note"
        self.below = False
        self.tail_x = 0

    def _fonts(self) -> tuple[QFont, QFont]:
        main, small = QFont(self.font()), QFont(self.font())
        main.setPixelSize(self.TEXT_PX)
        small.setPixelSize(self.SUB_PX)
        return main, small

    @staticmethod
    def _wrap(metrics: QFontMetrics, text: str, limit: int) -> Qt.TextFlag:
        """按词换行；有一个词自己就比一行宽（长网址）时才允许从中间断开。"""
        flags = Qt.TextFlag.TextWordWrap
        if any(word.isascii() and metrics.horizontalAdvance(word) > limit
               for word in text.split()):
            flags |= Qt.TextFlag.TextWrapAnywhere
        return flags

    def _rects(self) -> tuple[QRect, QRect]:
        """正文和小字各占多大：正文有几行算几行，小字最多三行。"""
        main, small = self._fonts()
        limit = self.MAX_WIDTH - 2 * self.PAD
        out = []
        for text, font, lines in ((self.text, main, 0), (self.sub, small, self.SUB_LINES)):
            if not text:
                out.append(QRect())
                continue
            metrics = QFontMetrics(font)
            rect = metrics.boundingRect(0, 0, limit, 10000,
                                        self._wrap(metrics, text, limit), text)
            if lines:
                rect.setHeight(min(rect.height(), metrics.lineSpacing() * lines))
            out.append(rect)
        return out[0], out[1]

    def show_text(self, text: str, sub: str = "", channel: str = "note") -> None:
        text = text.strip()
        if len(text) > MAX_CHARS:             # 别人说的长句：和 VRChat 一样到 144 个字为止
            text = text[:MAX_CHARS - 1].rstrip() + "…"
        self.text, self.sub, self.channel = text, sub.strip(), channel
        if not self.text:
            self.hide()
            return
        main, small = self._rects()
        width = max(main.width(), small.width(), 40) + 2 * self.PAD + 4
        height = main.height() + (small.height() + 3 if self.sub else 0) + 2 * self.PAD
        self.setFixedSize(min(width, self.MAX_WIDTH + 4), height + self.TAIL)
        self.update()

    def place(self, pet: QRect, area: QRect) -> None:
        """放在桌宠头顶；头顶没地方就放脚下，左右不出屏。"""
        center = pet.center().x()
        x = min(max(center - self.width() // 2, area.left()), area.right() - self.width() + 1)
        y = pet.top() - self.height() + pet.height() // 10
        below = y < area.top()
        if below:
            y = max(area.top(), min(pet.bottom(), area.bottom() - self.height() + 1))
        tail = min(max(center - x, 16), self.width() - 16)
        if below != self.below or tail != self.tail_x:
            self.below, self.tail_x = below, tail
            self.update()
        if self.pos() != QPoint(x, y):
            self.move(x, y)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        top = self.TAIL if self.below else 0
        box = QRectF(1.5, top + 1.5, self.width() - 3, self.height() - self.TAIL - 3)
        path = QPainterPath()
        path.addRoundedRect(box, RADIUS, RADIUS)
        tail = QPainterPath()
        edge = box.top() + 1 if self.below else box.bottom() - 1
        tip = 0.5 if self.below else self.height() - 0.5
        tail.moveTo(self.tail_x - 8, edge)
        tail.lineTo(self.tail_x, tip)
        tail.lineTo(self.tail_x + 8, edge)
        tail.closeSubpath()
        shape = path.united(tail)
        painter.fillPath(shape, BUBBLE_BG)
        painter.strokePath(shape, QPen(BUBBLE_EDGE, 1.0))
        main, small = self._rects()
        font_main, font_small = self._fonts()
        limit = self.MAX_WIDTH - 2 * self.PAD
        center = Qt.AlignmentFlag.AlignHCenter
        left, width = self.PAD, self.width() - 2 * self.PAD
        painter.setFont(font_main)
        painter.setPen(QColor(TEXT))
        painter.drawText(QRect(left, int(top) + self.PAD, width, main.height()),
                         int(self._wrap(QFontMetrics(font_main), self.text, limit) | center),
                         self.text)
        if self.sub:
            painter.setFont(font_small)
            painter.setPen(QColor(FADED))
            painter.drawText(QRect(left, int(top) + self.PAD + main.height() + 3, width,
                                   small.height()),
                             int(self._wrap(QFontMetrics(font_small), self.sub, limit) | center),
                             self.sub)
        painter.end()
