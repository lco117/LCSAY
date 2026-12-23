"""自己摆位置的顶层窗口（悬浮条、打字框、字幕……）在多块屏幕之间不画错。

几块屏幕缩放不一样时有个坑：窗口藏着的时候，它所在的屏幕断开或睡眠了，Qt 会把它
改挂到别的屏幕上。再显示时，系统窗口按「现在这块屏幕」的缩放开，内容却按「改挂的那块」
画，比窗口大一圈，右边和下边就被切掉；尺寸没变过，Qt 也不会自己重算。

每个这样的窗口配一个 `ScreenKeeper`：显示之前挂回它实际所在的屏幕，显示之后再核对一次
系统窗口的真实大小，对不上就按现在的缩放重设。
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtGui import QGuiApplication, QScreen
from PySide6.QtWidgets import QWidget

log = logging.getLogger("ui.screens")

#: 屏幕增减后等这么久再核对：系统要先把窗口挪完、缩放换完
SETTLE_MS = 400
#: 差这么多像素以内算取整误差
SLACK_PX = 2


def _on_windows() -> bool:
    return sys.platform == "win32" and QGuiApplication.platformName() == "windows"


def screen_of(window: QWidget) -> QScreen | None:
    """窗口（按它的位置）实际在哪块屏幕上；哪块都不沾就算主屏。"""
    return (QGuiApplication.screenAt(window.geometry().center())
            or QGuiApplication.primaryScreen())


def adopt(window: QWidget, screen: QScreen | None = None) -> bool:
    """把窗口挂到 `screen`（不给就按位置找）。挂的地方变了返回 True。"""
    target = screen or screen_of(window)
    if target is None or window.screen() is target:
        return False
    window.setScreen(target)
    return True


def native_size(window: QWidget) -> tuple[int, int] | None:
    """系统眼里这个窗口有多大（物理像素）；问不到返回 None。"""
    handle = window.windowHandle()
    if handle is None or not _on_windows():
        return None
    import ctypes
    from ctypes import wintypes

    rect = wintypes.RECT()
    if not ctypes.windll.user32.GetWindowRect(
            wintypes.HWND(int(handle.winId())), ctypes.byref(rect)):
        return None
    return rect.right - rect.left, rect.bottom - rect.top


def wanted_size(window: QWidget) -> tuple[int, int]:
    """按现在的缩放，内容要占多大（物理像素）。"""
    ratio = window.devicePixelRatioF()
    return round(window.width() * ratio), round(window.height() * ratio)


def refit(window: QWidget) -> bool:
    """窗口的真实大小和要画的内容对不上就重设。改过返回 True。"""
    real, want = native_size(window), wanted_size(window)
    if real is None or (abs(real[0] - want[0]) <= SLACK_PX
                        and abs(real[1] - want[1]) <= SLACK_PX):
        return False
    import ctypes
    from ctypes import wintypes

    no_move, no_zorder, no_activate = 0x0002, 0x0004, 0x0010
    ctypes.windll.user32.SetWindowPos(
        wintypes.HWND(int(window.winId())), None, 0, 0, want[0], want[1],
        no_move | no_zorder | no_activate)
    window.update()
    log.info("窗口大小和屏幕缩放对不上，已重设：%s %dx%d → %dx%d",
             type(window).__name__, *real, *want)
    return True


class ScreenKeeper(QObject):
    """跟着一个窗口走。`replace`：屏幕变了以后怎么重新摆它（不给就留在原位）。"""

    def __init__(self, window: QWidget, replace: Callable[[], None] | None = None) -> None:
        super().__init__(window)
        self.window = window
        self.replace = replace
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(SETTLE_MS)
        self._settle.timeout.connect(self._settled)
        self._check = QTimer(self)
        self._check.setSingleShot(True)
        self._check.setInterval(0)
        self._check.timeout.connect(self.check)
        window.installEventFilter(self)
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.screenAdded.connect(self._changed)
            app.screenRemoved.connect(self._changed)
            app.primaryScreenChanged.connect(self._changed)

    def eventFilter(self, _watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Show and not event.spontaneous():
            adopt(self.window)                  # 这时系统窗口还没亮出来
            self._check.start()
        return False

    def check(self) -> None:
        if self.window.isVisible():
            adopt(self.window)
            refit(self.window)

    def _changed(self, _screen: object = None) -> None:
        self._settle.start()

    def _settled(self) -> None:
        if not self.window.isVisible():
            return                              # 藏着的下次显示时会归位
        if self.replace is not None:
            self.replace()
        self.check()
