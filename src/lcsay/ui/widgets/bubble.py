"""全应用的悬浮说明：一进去就出现的气泡，浮在目标上方，底色跟强调色。

`setToolTip` 照常用，这里接管显示。一个控件上分好几块的（头像叠、柱子图）实现
`tip_at(pos) -> str`（空串 = 这里没有说明），气泡跟着鼠标走；有 `tip_left()` 的话鼠标离开时会叫它。
"""

from __future__ import annotations

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QMouseEvent, QPainter, QPainterPath
from PySide6.QtWidgets import QAbstractItemView, QApplication, QLabel, QWidget

from ..theme import current_tokens

MAX_TEXT_W = 420
PAD_X, PAD_Y = 10, 6
ARROW_W, ARROW_H = 12, 6
RADIUS = 8
GAP = 2                          # 箭头尖到目标之间
CURSOR_GAP = 8                   # 跟着鼠标时离指针多远
WATCH_MS = 200


class Bubble(QWidget):
    """气泡本体。不接鼠标，所以不会挡住底下控件的悬停。"""

    def __init__(self) -> None:
        super().__init__(None, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint
                         | Qt.WindowType.WindowTransparentForInput)
        self.setObjectName("BubbleTip")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.label = QLabel(self)
        self.above = True
        self.tip_x = 0                       # 箭头在气泡里的横坐标

    def text(self) -> str:
        return self.label.text()

    def _measure(self, text: str) -> None:
        color = current_tokens().accent_fg
        self.label.setStyleSheet(
            f"QLabel {{ background: transparent; color: {color}; font-size: 12px; }}")
        self.label.setWordWrap(False)
        self.label.setMinimumSize(0, 0)
        self.label.setMaximumSize(16777215, 16777215)
        self.label.setText(text)
        self.label.ensurePolished()
        size = self.label.sizeHint()
        if size.width() > MAX_TEXT_W:
            self.label.setWordWrap(True)
            size.setWidth(MAX_TEXT_W)
            size.setHeight(self.label.heightForWidth(MAX_TEXT_W))
        self.label.setFixedSize(size)
        self.resize(max(size.width() + 2 * PAD_X, ARROW_W + 2 * RADIUS),
                    size.height() + 2 * PAD_Y + ARROW_H)

    def popup(self, text: str, target: QRect, gap: int = GAP) -> None:
        """`target` 是屏幕坐标：气泡放在它上方，上面放不下才放下面。"""
        self._measure(text)
        center = target.center().x()
        screen = QGuiApplication.screenAt(target.center()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        y = target.top() - gap - self.height()
        self.above = y >= area.top()
        if not self.above:
            y = target.bottom() + gap + (CURSOR_GAP if gap == CURSOR_GAP else 0)
        x = max(area.left(), min(center - self.width() // 2, area.right() - self.width()))
        self.tip_x = max(RADIUS + ARROW_W // 2,
                         min(center - x, self.width() - RADIUS - ARROW_W // 2))
        self.label.move((self.width() - self.label.width()) // 2,
                        PAD_Y + (0 if self.above else ARROW_H))
        self.move(x, y)
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        top = 0 if self.above else ARROW_H
        body = QRectF(0, top, self.width(), self.height() - ARROW_H)
        path = QPainterPath()
        path.addRoundedRect(body, RADIUS, RADIUS)
        base = body.bottom() - 1 if self.above else body.top() + 1
        point = self.height() if self.above else 0
        arrow = QPainterPath()
        arrow.moveTo(QPointF(self.tip_x - ARROW_W / 2, base))
        arrow.lineTo(QPointF(self.tip_x, point))
        arrow.lineTo(QPointF(self.tip_x + ARROW_W / 2, base))
        arrow.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(t.accent))
        painter.drawPath(path.united(arrow))
        painter.end()


def _owner(widget: QWidget | None) -> QWidget | None:
    """自己或最近的有说明的祖先；到窗口为止。"""
    while widget is not None:
        if hasattr(widget, "tip_at") or widget.toolTip():
            return widget
        if widget.isWindow():
            return None
        widget = widget.parentWidget()
    return None


def _under_cursor(widget: QWidget) -> bool:
    return widget.rect().contains(widget.mapFromGlobal(QCursor.pos()))


class TipManager(QObject):
    """装在应用上的事件过滤器：进入就显示，离开、按下、滚动就收。"""

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.bubble = Bubble()
        self.owner: QWidget | None = None
        self._watch = QTimer(self)
        self._watch.setInterval(WATCH_MS)
        self._watch.timeout.connect(self._check)

    # ---------- 显示与收起 ----------
    def show_for(self, widget: QWidget, text: str, rect: QRect | None = None,
                 follow: bool = False) -> None:
        if not text:
            self.hide()
            return
        self.owner = widget
        if follow:
            at = QCursor.pos()
            self.bubble.popup(text, QRect(at, at), CURSOR_GAP)
        else:
            area = widget.rect() if rect is None else rect
            self.bubble.popup(text, QRect(widget.mapToGlobal(area.topLeft()), area.size()))
        self._watch.start()

    def hide(self) -> None:
        owner, self.owner = self.owner, None
        self._watch.stop()
        self.bubble.hide()
        if owner is not None and shiboken6.isValid(owner):
            owner.update()                          # 按自己有没有气泡换颜色的（问号）

    def showing(self, widget: QWidget) -> bool:
        return self.owner is widget and self.bubble.isVisible()

    def _check(self) -> None:
        """目标被删掉或藏起来时收不到离开事件。"""
        if self.owner is None or not shiboken6.isValid(self.owner) or not self.owner.isVisible():
            self.hide()

    def _enter(self, widget: QWidget) -> None:
        if (self.owner is not None and shiboken6.isValid(self.owner)
                and widget.isAncestorOf(self.owner) and _under_cursor(self.owner)):
            return          # 弹出气泡会让窗口重新报一遍进入；指针没动就别收，否则收了又弹没完没了
        owner = _owner(widget)
        if owner is None:
            self.hide()
        elif not hasattr(owner, "tip_at"):          # 分块的等鼠标移动时再定
            self.show_for(owner, owner.toolTip())

    def _leave(self, widget: QWidget) -> None:
        if hasattr(widget, "tip_left"):
            widget.tip_left()
        if self.owner is None or not shiboken6.isValid(self.owner):
            return
        if widget is self.owner or widget.isAncestorOf(self.owner):
            self.hide()
            outer = None if widget.isWindow() else _owner(widget.parentWidget())
            if outer is not None and not hasattr(outer, "tip_at") and _under_cursor(outer):
                self.show_for(outer, outer.toolTip())

    # ---------- 表格单元格 ----------
    def _cell(self, view: QAbstractItemView, pos: QPoint) -> None:
        index = view.indexAt(pos)
        text = str(index.data(Qt.ItemDataRole.ToolTipRole) or "") if index.isValid() else ""
        rect = view.visualRect(index) if text else QRect()
        shown = str(index.data(Qt.ItemDataRole.DisplayRole) or "") if text else ""
        # 说明就是格子里的字、而且字放得下：不用再弹一遍
        if text == shown and view.fontMetrics().horizontalAdvance(shown) + 12 <= rect.width():
            text = ""
        if text:
            self.show_for(view.viewport(), text, rect)
        elif self.owner is view.viewport():
            self.hide()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.Wheel,
                    QEvent.Type.ApplicationDeactivate):
            if self.owner is not None:
                self.hide()
            return False
        if not isinstance(obj, QWidget) or obj.window() is self.bubble:
            return False                            # 气泡自己和里面的字不算
        parent = obj.parentWidget()
        view = (parent if isinstance(parent, QAbstractItemView) and parent.viewport() is obj
                else None)
        if view is not None:
            if kind == QEvent.Type.Enter:
                obj.setMouseTracking(True)
            elif isinstance(event, QMouseEvent) and kind == QEvent.Type.MouseMove:
                self._cell(view, event.position().toPoint())
            elif kind == QEvent.Type.Leave and self.owner is obj:
                self.hide()
            return kind == QEvent.Type.ToolTip
        if kind == QEvent.Type.Enter:
            self._enter(obj)
        elif kind == QEvent.Type.Leave:
            self._leave(obj)
        elif (isinstance(event, QMouseEvent) and kind == QEvent.Type.MouseMove
              and hasattr(obj, "tip_at")):
            self.show_for(obj, obj.tip_at(event.position().toPoint()), follow=True)
        elif kind == QEvent.Type.ToolTipChange and obj is self.owner:
            if not hasattr(obj, "tip_at"):
                self.show_for(obj, obj.toolTip())
        elif kind == QEvent.Type.Hide and obj is self.owner:
            self.hide()
        elif kind == QEvent.Type.ToolTip:
            return _owner(obj) is not None          # 系统那种提示框不再出
        return False


_manager: TipManager | None = None


def tips() -> TipManager:
    """全应用一个；第一次要的时候装上。"""
    global _manager
    app = QApplication.instance()
    assert app is not None
    if _manager is None or not shiboken6.isValid(_manager):
        _manager = TipManager(app)
        app.installEventFilter(_manager)
    return _manager
