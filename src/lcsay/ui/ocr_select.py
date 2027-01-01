"""框选覆盖层：每块屏幕一层遮罩，拖出一个矩形 = 一块识别区域，Esc 取消。

唤起的那一刻先抓一张整个虚拟屏幕，覆盖层铺的是这张定格图，识别用的也是从它上面
裁下来的像素 —— 框的过程中画面不动，看到什么就识别什么。抓不到时退回半透明遮罩。

坐标有两套：
- 画框、摆结果窗口用 Qt 的逻辑坐标
- 抓屏用物理像素（Linux 上是 X11 的坐标；Qt 6 进程是按显示器感知 DPI 的，
  GDI 的 BitBlt 认物理像素）。
  在 Windows 上直接问系统指针位置（GetCursorPos），各屏缩放不同也不会错位。
"""

from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass, field

import numpy as np
from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QImage,
    QPainter,
    QPen,
    QScreen,
)
from PySide6.QtWidgets import QWidget

from ..i18n import tr
from ..screen import grab, virtual_screen
from .theme import current_tokens

log = logging.getLogger("ui.ocr")

MIN_SIDE = 16                 # 只点了一下（框比这小）就当取消
HINT = "框选区域 · Esc 取消"


@dataclass(frozen=True)
class Selection:
    """一次框选的结果。`physical` 给抓屏，`logical` 给摆窗口。"""

    physical: tuple[int, int, int, int]       # left, top, right, bottom（物理像素）
    logical: QRect                             # 全局逻辑坐标
    # 从定格图上裁下的 BGR 像素；没抓到定格图时是 None，由引擎现抓
    frame: np.ndarray | None = field(default=None, compare=False)


def cursor_physical(fallback: QPoint, screen: QScreen | None) -> tuple[int, int]:
    """指针的物理像素坐标。非 Windows（或拿不到）就按这块屏的缩放比换算。"""
    if sys.platform == "win32":
        try:
            point = wintypes.POINT()
            if ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
                return int(point.x), int(point.y)
        except Exception:                       # noqa: BLE001
            pass
    elif QGuiApplication.platformName() == "xcb":
        from ..linux import x11

        at = x11.pointer()
        if at is not None:
            return at
    ratio = screen.devicePixelRatio() if screen is not None else 1.0
    return round(fallback.x() * ratio), round(fallback.y() * ratio)


def window_physical(hwnd: int) -> tuple[int, int, int, int] | None:
    """窗口在虚拟屏幕上的物理像素矩形。各屏缩放不同时，自己按比例换算会错位。"""
    if sys.platform != "win32":
        if QGuiApplication.platformName() != "xcb":
            return None
        from ..linux import x11

        area = x11.window_area(hwnd)
        return area and (area[0], area[1], area[0] + area[2], area[1] + area[3])
    try:
        rect = wintypes.RECT()
        if ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:                           # noqa: BLE001
        pass
    return None


class Snapshot:
    """唤起框选那一刻的整个虚拟屏幕。"""

    def __init__(self, frame: np.ndarray, left: int, top: int,
                 scale: tuple[float, float] = (1.0, 1.0)) -> None:
        self.frame, self.left, self.top = frame, left, top
        # 坐标上的一格在图里是几个像素：Wayland 缩放过的屏幕上不是 1
        self.scale = scale
        height, width = frame.shape[:2]
        # 转一次 RGB32：拖动时每次重画都要贴它，别让 Qt 每次现转
        self.image = QImage(frame.data, width, height, width * 3,
                            QImage.Format.Format_BGR888).convertToFormat(
                                QImage.Format.Format_RGB32)

    @classmethod
    def take(cls) -> Snapshot | None:
        try:
            if sys.platform == "linux":
                from ..linux import screen as linux_screen

                shot = linux_screen.desktop()
                area = virtual_screen()
                return None if shot is None else cls(shot, area[0], area[1],
                                                     linux_screen.scale_of(shot, area))
            left, top, _width, _height = virtual_screen()
            frame = grab(None)
        except Exception as exc:                # noqa: BLE001
            log.info("定格画面失败：%s", exc)
            return None
        return None if frame is None else cls(frame, left, top)

    def source(self, rect: tuple[int, int, int, int]) -> QRectF:
        """虚拟屏幕物理矩形 → 定格图里的区域。"""
        x0, y0, x1, y1 = rect
        sx, sy = self.scale
        return QRectF((x0 - self.left) * sx, (y0 - self.top) * sy, (x1 - x0) * sx,
                      (y1 - y0) * sy)

    def crop(self, rect: tuple[int, int, int, int]) -> np.ndarray | None:
        x0, y0, x1, y1 = rect
        height, width = self.frame.shape[:2]
        x0, x1 = (min(max(round((v - self.left) * self.scale[0]), 0), width) for v in (x0, x1))
        y0, y1 = (min(max(round((v - self.top) * self.scale[1]), 0), height) for v in (y0, y1))
        if x1 - x0 < 8 or y1 - y0 < 8:
            return None
        return self.frame[y0:y1, x0:x1].copy()


class _ScreenLayer(QWidget):
    """盖住一块屏幕的那一层。"""

    def __init__(self, picker: RegionPicker, screen: QScreen) -> None:
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                         | Qt.WindowType.WindowStaysOnTopHint)
        self.picker = picker
        self.screen_ref = screen
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(screen.geometry())
        # armed：必须先在这一层里按下过鼠标，松手才算数（覆盖层弹出来时别处正按着的
        # 那次松手会投给新窗口，没有这个标记就会拿一个假矩形去识别）
        self.armed = False
        self.start = QPoint()
        self.current = QPoint()
        self.start_physical = (0, 0)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        shot = self.picker.shot
        rect = window_physical(int(self.winId())) if shot is not None else None
        # 定格图和它在本屏上的区域；两样缺一就走半透明遮罩
        frozen = (None if shot is None or rect is None
                  else (shot.image, shot.source(rect)))
        if frozen is not None:
            painter.drawImage(QRectF(self.rect()), *frozen)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 90))
        if self.armed:
            box = QRect(self.start, self.current).normalized()
            if frozen is not None:              # 选区里露出没压暗的定格图
                painter.save()
                painter.setClipRect(box)
                painter.drawImage(QRectF(self.rect()), *frozen)
                painter.restore()
            else:                               # 没有定格图：挖个洞露出实时画面
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
                painter.fillRect(box, Qt.GlobalColor.transparent)
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.fillRect(box, QColor(77, 163, 255, 28))
            painter.setPen(QPen(QColor(current_tokens().accent), 2))
            painter.drawRect(QRectF(box).adjusted(1, 1, -1, -1))
        if self.screen_ref is QGuiApplication.primaryScreen():
            font = QFont()
            font.setPixelSize(12)
            painter.setFont(font)
            text = tr(HINT)
            width = painter.fontMetrics().horizontalAdvance(text) + 20
            pill = QRectF((self.width() - width) / 2, 12, width, 24)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(15, 20, 26, 150))
            painter.drawRoundedRect(pill, 12, 12)
            painter.setPen(QColor(255, 255, 255, 200))
            painter.drawText(pill, int(Qt.AlignmentFlag.AlignCenter), text)
        painter.end()

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            self.picker.cancel()                # 右键 = 取消
            return
        self.armed = True
        self.start = self.current = event.position().toPoint()
        self.start_physical = cursor_physical(event.globalPosition().toPoint(), self.screen_ref)
        self.update()

    def mouseMoveEvent(self, event) -> None:
        if self.armed:
            self.current = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if not self.armed or event.button() != Qt.MouseButton.LeftButton:
            return                              # 没在这里按下过：这次松手不是我的
        self.armed = False
        end_physical = cursor_physical(event.globalPosition().toPoint(), self.screen_ref)
        local = QRect(self.start, event.position().toPoint()).normalized()
        x0, y0 = self.start_physical
        x1, y1 = end_physical
        physical = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        logical = local.translated(self.geometry().topLeft())
        if local.width() < MIN_SIDE or local.height() < MIN_SIDE:
            self.picker.cancel()                # 只点了一下：当取消
            return
        shot = self.picker.shot
        frame = shot.crop(physical) if shot is not None else None
        self.picker.finish(Selection(physical=physical, logical=logical, frame=frame))

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.picker.cancel()
            return
        super().keyPressEvent(event)


class RegionPicker:
    """一次框选：每块屏幕一层，框完或取消就全部收掉。

    `on_blind`：抓不到定格图时改调它、不开框选。没给就照样开，识别时再现抓。
    """

    def __init__(self, on_done: Callable[[Selection], None],
                 on_cancel: Callable[[], None] | None = None,
                 on_blind: Callable[[], None] | None = None) -> None:
        self.on_done = on_done
        self.on_cancel = on_cancel
        self.on_blind = on_blind
        self.layers: list[_ScreenLayer] = []
        self.active = False
        self.shot: Snapshot | None = None

    def start(self) -> None:
        self.active = True                      # Wayland 上截图时界面还能动，别再来一次
        self.shot = Snapshot.take()             # 必须在任何一层覆盖层露面之前
        if not self.active:                     # 等的时候被取消了
            self.shot = None
            return
        if self.shot is None and self.on_blind is not None:
            self.active = False
            self.on_blind()
            return
        cursor_screen = QGuiApplication.screenAt(QCursor.pos())   # 键盘焦点给指针所在那块屏
        for screen in QGuiApplication.screens():
            layer = _ScreenLayer(self, screen)
            self.layers.append(layer)
            if sys.platform == "linux":         # 不全屏的话，顶栏和任务栏那两条会露在外面
                layer.showFullScreen()
            else:
                layer.show()
        focus = next((layer for layer in self.layers if layer.screen_ref is cursor_screen),
                     self.layers[0] if self.layers else None)
        if focus is not None:
            focus.raise_()
            focus.activateWindow()
            focus.setFocus()

    def _close(self) -> None:
        self.active = False
        self.shot = None                        # 整屏像素不小，用完就放
        layers, self.layers = self.layers, []
        for layer in layers:
            layer.close()

    def cancel(self) -> None:
        if not self.active:
            return
        self._close()
        if self.on_cancel is not None:
            self.on_cancel()

    def finish(self, selection: Selection) -> None:
        if not self.active:
            return
        self._close()
        self.on_done(selection)
