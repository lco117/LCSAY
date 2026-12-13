"""把真实主窗口搬进 VR：渲成图，再把射线点击翻译成 Qt 事件。

VR 里看到的就是电脑上那个窗口（页面、开关、窗口内弹层都一样）。下拉列表和菜单是
独立的顶层小窗，要单独拼到画面上、单独把事件发给它。

滚页面两种办法：手柄摇杆，或按住扳机上下拖。

控件上设 `desktopOnly=True` 表示 VR 里不许点（会弹系统对话框、要实体键盘、或会把
窗口收走）；子控件设 `False` 可以豁免。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QSize, Qt
from PySide6.QtGui import QImage, QMouseEvent, QPainter, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QAbstractSlider,
    QAbstractSpinBox,
    QApplication,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from ..widgets.bubble import tips

log = logging.getLogger("ui.vr.mirror")

#: VR 里用的窗口尺寸：固定下来，字不会因为电脑上窗口拉得很大而变小
VR_SIZE = (1100, 760)
#: 纹理相对逻辑尺寸的倍数
RENDER_SCALE = 1.25
#: 虚拟键盘装得下的最长文字；更长的内容在 VR 里改会被截断
TEXT_LIMIT = 2000
#: 按住后上下移动超过这么多才算拖页面；射线手抖不能把点击变成拖动
DRAG_START = 18

BLOCKED = "blocked"            # 点了 VR 里不能用的控件
TOO_LONG = "too_long"          # 内容太长，不开键盘


@dataclass
class TextRequest:
    """点中了一个能打字的控件：该弹虚拟键盘了。"""

    widget: QWidget
    text: str
    password: bool = False
    multiline: bool = False


def desktop_only(widget: QWidget | None) -> bool:
    while widget is not None:
        flag = widget.property("desktopOnly")
        if flag is not None:
            return bool(flag)
        widget = widget.parentWidget()
    return False


def text_request(widget: QWidget | None) -> TextRequest | str | None:
    """从被点中的控件往上找第一个能打字的。"""
    while widget is not None:
        if isinstance(widget, QAbstractSpinBox):
            if widget.isReadOnly():
                return None
            return TextRequest(widget, widget.text())
        if isinstance(widget, QLineEdit):
            if isinstance(widget.parentWidget(), QAbstractSpinBox):
                widget = widget.parentWidget()
                continue
            if widget.isReadOnly():
                return None
            password = widget.echoMode() != QLineEdit.EchoMode.Normal
            if len(widget.text()) > TEXT_LIMIT:
                return TOO_LONG
            # 密钥不回填到 VR 键盘里：从空开始输
            return TextRequest(widget, "" if password else widget.text(), password=password)
        if isinstance(widget, QPlainTextEdit | QTextEdit):
            if widget.isReadOnly():
                return None
            text = widget.toPlainText()
            if len(text) > TEXT_LIMIT:
                return TOO_LONG
            return TextRequest(widget, text, multiline=True)
        widget = widget.parentWidget()
    return None


def scroll_area_of(widget: QWidget | None) -> QAbstractScrollArea | None:
    """往外找第一个能上下滚的区域。"""
    while widget is not None:
        if isinstance(widget, QAbstractScrollArea):
            bar = widget.verticalScrollBar()
            if bar.maximum() > bar.minimum():
                return widget
        widget = widget.parentWidget()
    return None


def apply_text(request: TextRequest, text: str) -> bool:
    """虚拟键盘按了完成。写不进去（控件没了、数字框里不是数字）返回 False。"""
    widget = request.widget
    if not shiboken6.isValid(widget):
        return False
    if isinstance(widget, QAbstractSpinBox):
        try:
            number = float(text.strip().replace(",", "."))
            current = widget.value()  # type: ignore[attr-defined]
            widget.setValue(type(current)(number))  # type: ignore[attr-defined]
        except (ValueError, OverflowError):
            return False
        return True
    if isinstance(widget, QLineEdit):
        if request.password and not text:
            return True                         # 什么都没输：原来的密钥不动
        widget.setText(text)
        widget.editingFinished.emit()
        return True
    if isinstance(widget, QPlainTextEdit | QTextEdit):
        widget.setPlainText(text)
        return True
    return False


class WindowMirror:
    def __init__(self, window: QWidget,
                 schedule: Callable[[], None] | None = None) -> None:
        self.window = window
        self.active = False
        self._saved: tuple[bool, QSize] | None = None
        self._grab: QWidget | None = None       # 按下后移动 / 松开都发给它
        self._swallow = False                   # 这一次按下已经处理掉了
        self._last = QPoint(0, 0)
        self._pressed_at = QPoint(0, 0)
        self._drag: tuple[QAbstractScrollArea, int] | None = None   # 区域, 起拖时的位置
        self._wheel_rest = [0.0, 0.0]           # 不够一格最小单位的滚动量攒着

    # ---------- 进出 VR ----------
    def enter(self) -> None:
        if self.active:
            return
        self.active = True
        window = self.window
        window.setProperty("mirrored", True)
        maximized = window.isMaximized()
        if maximized:
            window.showNormal()
        self._saved = (maximized, window.size())
        window.resize(*VR_SIZE)

    def leave(self) -> None:
        if not self.active:
            return
        self.active = False
        self._grab = None
        self._drag = None
        popup = QApplication.activePopupWidget()
        if popup is not None:
            popup.close()
        window = self.window
        window.setProperty("mirrored", False)
        if self._saved is not None:
            maximized, size = self._saved
            window.resize(size)
            if maximized and window.isVisible():
                window.showMaximized()
            self._saved = None

    # ---------- 画面 ----------
    def logical_size(self) -> tuple[int, int]:
        return self.window.width(), self.window.height()

    def frame(self) -> QImage:
        width, height = self.logical_size()
        image = QImage(round(width * RENDER_SCALE), round(height * RENDER_SCALE),
                       QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.black)
        painter = QPainter(image)
        painter.scale(RENDER_SCALE, RENDER_SCALE)
        self.window.render(painter, QPoint(0, 0))
        popup = QApplication.activePopupWidget()
        if popup is not None:
            self._keep_inside(popup)
            popup.render(painter, self.window.mapFromGlobal(popup.mapToGlobal(QPoint(0, 0))))
        bubble = tips().bubble                  # 「?」和悬停说明是单独的小窗
        if bubble.isVisible():
            at = self.window.mapFromGlobal(bubble.mapToGlobal(QPoint(0, 0)))
            x = max(0, min(at.x(), self.window.width() - bubble.width()))
            y = max(0, min(at.y(), self.window.height() - bubble.height()))
            bubble.render(painter, QPoint(x, y))
        painter.end()
        return image

    def _keep_inside(self, popup: QWidget) -> None:
        """弹层按电脑屏幕摆位置，可能伸出窗口外；VR 里只有窗口这一块，挪回来。"""
        at = self.window.mapFromGlobal(popup.mapToGlobal(QPoint(0, 0)))
        x = max(0, min(at.x(), self.window.width() - popup.width()))
        y = max(0, min(at.y(), self.window.height() - popup.height()))
        if x != at.x() or y != at.y():
            popup.move(self.window.mapToGlobal(QPoint(x, y)))

    # ---------- 输入 ----------
    def _hit(self, point: QPoint) -> tuple[QWidget | None, QPoint]:
        """（接收事件的控件, 全局坐标）。弹层开着时点在它外面返回 None。"""
        glob = self.window.mapToGlobal(point)
        popup = QApplication.activePopupWidget()
        top = popup if popup is not None else self.window
        local = top.mapFromGlobal(glob)
        if popup is not None and not popup.rect().contains(local):
            return None, glob
        return top.childAt(local) or top, glob

    def _send(self, target: QWidget, kind: QEvent.Type, glob: QPoint,
              button: Qt.MouseButton, buttons: Qt.MouseButton) -> None:
        local = QPointF(target.mapFromGlobal(glob))
        event = QMouseEvent(kind, local, QPointF(glob), button, buttons,
                            Qt.KeyboardModifier.NoModifier)
        QCoreApplication.sendEvent(target, event)

    def pointer(self, kind: str, x: float, y: float) -> TextRequest | str | None:
        """`kind`：move / down / up；`x, y` 是 SteamVR 的坐标（原点在左下角）。"""
        point = QPoint(round(x), round(self.window.height() - y))
        self._last = point
        if self._grab is not None and not shiboken6.isValid(self._grab):
            self._grab = None
        if kind == "down":
            self._pressed_at = point
            self._drag = None
            target, glob = self._hit(point)
            self._swallow = True
            if target is None:                  # 点在弹层外面：只收起弹层
                popup = QApplication.activePopupWidget()
                if popup is not None:
                    popup.close()
                return None
            if desktop_only(target):
                return BLOCKED
            self._swallow = False
            self._grab = target
            # 先补一个移动：下拉列表靠它知道指着哪一项，射线抖动小时未必先来过 move
            self._send(target, QEvent.Type.MouseMove, glob,
                       Qt.MouseButton.NoButton, Qt.MouseButton.NoButton)
            focus: QWidget | None = target
            while focus is not None:
                if focus.focusPolicy() & Qt.FocusPolicy.ClickFocus:
                    focus.setFocus(Qt.FocusReason.MouseFocusReason)
                    break
                focus = focus.parentWidget()
            self._send(target, QEvent.Type.MouseButtonPress, glob,
                       Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
            return None
        if kind == "move":
            if self._dragged(point):
                return None
            if self._grab is not None:
                self._send(self._grab, QEvent.Type.MouseMove,
                           self.window.mapToGlobal(point),
                           Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton)
            else:
                target, glob = self._hit(point)
                if target is not None:
                    self._send(target, QEvent.Type.MouseMove, glob,
                               Qt.MouseButton.NoButton, Qt.MouseButton.NoButton)
            return None
        if kind == "up":
            if self._drag is not None:
                self._drag, self._grab = None, None
                return None
            target, self._grab = self._grab, None
            if self._swallow or target is None:
                self._swallow = False
                return None
            glob = self.window.mapToGlobal(point)
            inside = target.rect().contains(target.mapFromGlobal(glob))
            # 先判定要不要弹键盘：松开事件可能让这个控件消失
            request = text_request(target) if inside else None
            self._send(target, QEvent.Type.MouseButtonRelease, glob,
                       Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
            return request
        return None

    def _dragged(self, point: QPoint) -> bool:
        """按住上下拖 = 滚页面。返回 True 表示这次移动已经当拖动用掉了。"""
        if self._drag is None:
            grab = self._grab
            moved = point - self._pressed_at
            if grab is None or abs(moved.y()) < DRAG_START or abs(moved.y()) <= abs(moved.x()):
                return False
            if isinstance(grab, QAbstractSlider) or grab.property("ownDrag"):  # 自己要用拖动
                return False
            area = scroll_area_of(grab)
            if area is None:
                return False
            popup = QApplication.activePopupWidget()
            if popup is not None and not popup.isAncestorOf(grab) and popup is not grab:
                popup.close()                           # 按在下拉框上起拖：刚弹的列表收掉
            self._cancel_press(grab)
            self._drag = (area, area.verticalScrollBar().value())
        area, start = self._drag
        if shiboken6.isValid(area):
            area.verticalScrollBar().setValue(start - (point.y() - self._pressed_at.y()))
        return True

    def _cancel_press(self, target: QWidget) -> None:
        """在控件外面松开：按钮、开关就不会当成点击。"""
        away = target.mapToGlobal(QPoint(-1000, -1000))
        self._send(target, QEvent.Type.MouseMove, away,
                   Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton)
        self._send(target, QEvent.Type.MouseButtonRelease, away,
                   Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)

    def scroll(self, dx: float, dy: float) -> None:
        target, glob = self._hit(self._last)
        steps = []
        for axis, amount in enumerate((dx, dy)):
            total = self._wheel_rest[axis] + amount * 120
            steps.append(int(total))
            self._wheel_rest[axis] = total - int(total)
        if target is None or not any(steps):
            return
        # 自己发的滚轮事件 Qt 不会往外层传：指着的控件不要，就一层层往上交给滚动区
        while target is not None:
            event = QWheelEvent(QPointF(target.mapFromGlobal(glob)), QPointF(glob),
                                QPoint(0, 0), QPoint(*steps), Qt.MouseButton.NoButton,
                                Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase,
                                False)
            QCoreApplication.sendEvent(target, event)
            if event.isAccepted() or target.isWindow():
                return
            target = target.parentWidget()
