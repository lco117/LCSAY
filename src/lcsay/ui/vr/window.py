"""游戏里直接叫出软件窗口：不开 SteamVR 菜单，窗口立在身前，手柄指着扣扳机操作。

画面和点击走 `WindowMirror`（和仪表盘里那页是同一套），这里只管把窗口摆在空间里、
把手柄射线换算成窗口坐标。游戏同样会收到这些扳机。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage, QPainter, QPen

from ...vr import frame as geometry
from ...vr.openvr_api import WINDOW_KEY
from .mirror import RENDER_SCALE, WindowMirror
from .ocr import ACCENT, POINTER_TILT_DEG

#: 两手拉开多远对应多宽：窗口宽 = 两手距离 × 这个数
WIDTH_PER_SPAN = 1.6
MIN_WIDTH_M, MAX_WIDTH_M = 0.5, 2.4
DISTANCE_M = 1.0
DROP_M = 0.1
REFRESH_S = 1 / 8
BUSY_S = 1 / 20


class VrWindow:
    """`pointer(kind, x, y)` 由控制器给（和仪表盘共用的点击处理）。"""

    def __init__(self, submit: Callable[[int, str, QImage], None],
                 pointer: Callable[[str, float, float, int], None],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.submit = submit
        self.pointer = pointer
        self.clock = clock
        self.backend: Any = None
        self.mirror: WindowMirror | None = None
        self.handle = 0
        self.is_open = False
        self.panel: geometry.Panel | None = None
        self.hand = "right"
        self._cursor: tuple[float, float] | None = None
        self._down = False
        self._armed = False                     # 叫出它的那次扳机要先松开
        self._dirty = True
        self._drawn_at = 0.0

    def attach(self, backend: Any) -> None:
        self.backend = backend
        self.handle = backend.create_overlay(WINDOW_KEY, "LCSAY window")
        backend.set_sort_order(self.handle, 8)

    def detach(self) -> None:
        self.backend = None
        self.handle = 0
        self.is_open = self._down = False
        self.panel = None

    def open(self, mirror: WindowMirror, hand: str, width_m: float) -> bool:
        backend = self.backend
        if backend is None:
            return False
        hmd, _hands = backend.poses()
        if hmd is None:
            return False
        self.mirror, self.hand = mirror, hand
        mirror.enter()
        self.panel = geometry.Panel(geometry.in_front(hmd, DISTANCE_M, DROP_M), 1.0, 1.0)
        self.resize(width_m)
        self.is_open = True
        self._armed = self._down = False
        self._cursor = None
        self._draw()
        backend.set_visible(self.handle, True)
        return True

    def resize(self, width_m: float) -> float:
        """改宽度（高按窗口比例），位置不动；返回实际用的宽度。"""
        assert self.panel is not None and self.mirror is not None
        width_m = max(MIN_WIDTH_M, min(MAX_WIDTH_M, width_m))
        width, height = self.mirror.logical_size()
        self.panel = geometry.Panel(self.panel.matrix, width_m, width_m * height / width)
        self.backend.place_absolute(self.handle, self.panel.matrix, width_m)
        return width_m

    def hold(self) -> None:
        """扳机另有用处（双手手势）：按着的点击作废，松开之前不再认。"""
        if self._down and self.mirror is not None:
            self.mirror.pointer("up", -1000, -1000)
        self._down = self._armed = False

    def close(self) -> None:
        if not self.is_open:
            return
        self.is_open = False
        if self.backend is not None:
            self.backend.set_visible(self.handle, False)
        if self.mirror is not None:
            if self._down:                      # 按着的时候收掉：补一个松开
                self.mirror.pointer("up", -1000, -1000)
            self.mirror.leave()
        self._down = False

    def aim(self, matrix: Any) -> tuple[float, float] | None:
        if not self.is_open or self.panel is None or matrix is None:
            return None
        origin, direction = geometry.pointer_ray(matrix, POINTER_TILT_DEG)
        return self.panel.hit(origin, direction)

    def scroll_or_click(self, kind: str, uv: tuple[float, float]) -> None:
        assert self.mirror is not None
        width, height = self.mirror.logical_size()
        self.pointer(kind, uv[0] * width, (1.0 - uv[1]) * height, self.handle)

    def step(self, triggers: dict[str, bool]) -> None:
        if not self.is_open or self.backend is None:
            return
        if not self._armed:
            self._armed = not any(triggers.values())
        matrices = self.backend.hand_matrices()
        if not self._down:                      # 没按着：谁扣扳机听谁的，否则看哪只手指着
            order = sorted(matrices, key=lambda h: (not triggers.get(h), h != self.hand))
            self.hand = next((h for h in order if self.aim(matrices[h]) is not None), self.hand)
        uv = self.aim(matrices.get(self.hand))
        pressed = bool(triggers.get(self.hand)) and self._armed
        if uv is not None and uv != self._cursor:
            self._cursor = uv
            self.scroll_or_click("move", uv)
            self._dirty = True
        if pressed and not self._down and uv is not None:
            self._down = True
            self.scroll_or_click("down", uv)
            self._dirty = True
        elif not pressed and self._down and self._cursor is not None:
            self._down = False
            self.scroll_or_click("up", self._cursor)
            self._dirty = True
        wait = BUSY_S if self._dirty else REFRESH_S
        if self.clock() - self._drawn_at >= wait:
            self._draw()

    def _draw(self) -> None:
        assert self.mirror is not None
        image = self.mirror.frame()
        if self._cursor is not None:
            width, height = self.mirror.logical_size()
            painter = QPainter(image)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(255, 255, 255), 2))
            painter.setBrush(ACCENT)
            at = QPointF(self._cursor[0] * width * RENDER_SCALE,
                         self._cursor[1] * height * RENDER_SCALE)
            painter.drawEllipse(at, 7, 7)
            painter.end()
        self.submit(self.handle, "window", image)
        self._dirty = False
        self._drawn_at = self.clock()
