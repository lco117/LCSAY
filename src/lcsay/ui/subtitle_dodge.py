"""鼠标指到锁定的字幕上时，字幕变淡，露出后面的东西（VRChat 的打字框、菜单、别的窗口）。

锁定的字幕鼠标点得穿，但看不见底下是什么。游戏锁住鼠标转视角时不算；鼠标停着不动一会儿就恢复，
免得鼠标随手放在那儿，字幕一直看不清。
"""

from __future__ import annotations

import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QPoint, QPropertyAnimation, QTimer
from PySide6.QtGui import QCursor

from ..screen import cursor_free

LOOK_MS = 80                   # 隔多久看一次鼠标在哪
FADE_MS = 140
FAINT = 0.15                   # 变淡后还剩多少
IDLE_S = 6.0                   # 鼠标不动这么久就恢复


class Dodge(QObject):
    """`window` 要有 `shown_rects()`（窗口坐标里每一块字幕在哪）。"""

    def __init__(self, window, where: Callable[[], QPoint] = QCursor.pos,
                 free: Callable[[], bool] = cursor_free,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(window)
        self.window = window
        self._where, self._free, self._clock = where, free, clock
        self._at = QPoint()
        self._moved = -1e9
        self.faint = False
        self._timer = QTimer(self)
        self._timer.setInterval(LOOK_MS)
        self._timer.timeout.connect(self.look)
        self._fade = QPropertyAnimation(window, b"windowOpacity", self)
        self._fade.setDuration(FADE_MS)

    def set_active(self, on: bool) -> None:
        """字幕没显示、没锁定或关了这一项时不看鼠标。"""
        if on and not self._timer.isActive():
            self._at = self._where()                # 鼠标本来就放在那儿：不算指过来
            self._timer.start()
        elif not on:
            self._timer.stop()
            if self.faint:
                self.faint = False
                self._fade.stop()
                self.window.setWindowOpacity(1.0)

    def look(self) -> None:
        at, now = self._where(), self._clock()
        if at != self._at:
            self._at, self._moved = at, now
        spot = at - self.window.geometry().topLeft()
        over = (now - self._moved < IDLE_S
                and any(rect.contains(spot) for rect in self.window.shown_rects())
                and self._free())
        if over != self.faint:
            self.faint = over
            self._fade.stop()
            self._fade.setStartValue(self.window.windowOpacity())
            self._fade.setEndValue(FAINT if over else 1.0)
            self._fade.start()
