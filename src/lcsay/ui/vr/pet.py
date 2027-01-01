"""VR 里的吉祥物译译：跟着视线、只有自己看得到，气泡里留着最后一句译文。

和桌面桌宠同一套画法与状态机，但不走动、不掉落；开关和摆放位置在「VR」页单独设。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QPoint, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QRegion
from PySide6.QtWidgets import QWidget

from ...pet_brain import Area, PetBrain
from ...vr import frame as geometry
from ...vr.openvr_api import PET_KEY
from ..context import AppContext
from ..pet import art
from ..pet.controller import chatbox_text
from ..pet.window import PetBubble

#: 画布宽度和气泡那块的高度（像素）
CANVAS_W = PetBubble.MAX_WIDTH + 8
#: 放得下 9 行（VRChat 气泡的上限）再多一行
BUBBLE_H = 260
#: 桌宠在画布里的大小固定（VR 里多大由 vr_pet_size 定，和电脑屏幕无关）
PET_W = 128
PET_H = round(PET_W * art.CANVAS.height() / art.CANVAS.width())
CANVAS_H = BUBBLE_H + PET_H
#: 纹理倍数
SCALE = 2
#: 离头多远（米）
DISTANCE = 1.0
#: 气泡里的话留多久（秒）：下一句来了就换掉
HOLD_S = 60.0
#: 手柄指着它时放大多少（游戏里没有激光线，靠这个知道指中了）
HOVER_SCALE = 1.18
#: 指中之后判定范围也放宽这么多：手轻微晃动不会忽大忽小
HOVER_SLACK = 1.3
#: 两次传图至少隔这么久
REFRESH_S = 1 / 15


class VrPet(QObject):
    def __init__(self, ctx: AppContext, submit: Callable[[int, str, QImage], None],
                 clock: Callable[[], float] = time.monotonic,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.submit = submit
        self.clock = clock
        self.backend: Any = None
        self.handle = 0
        self.brain = PetBrain(clock())
        self.brain.wander = self.brain.gravity = False
        self.bubble: PetBubble | None = None
        self.text = ""
        self.hovered = False
        self.channel = "note"
        self._until = 0.0
        self._shown = False
        self._placed: tuple | None = None
        self._drawn: tuple | None = None
        self._drawn_at = 0.0
        self._ticked = clock()
        ctx.bridge.engine_event.connect(self._on_event)
        ctx.bridge.state.connect(self._on_state)
        if ctx.speaker is not None:
            ctx.speaker.listening_changed.connect(self._on_speaker)

    @property
    def enabled(self) -> bool:
        return bool(self.ctx.settings.vr_pet_enabled)

    # ---------- 连接 ----------
    def attach(self, backend: Any) -> None:
        self.backend = backend
        self.handle = backend.create_overlay(PET_KEY, "LCSAY pet")
        backend.set_sort_order(self.handle, 5)
        self._shown = False
        self._placed = self._drawn = None

    def detach(self) -> None:
        self.backend = None
        self.handle = 0
        self._shown = False
        self._placed = self._drawn = None

    # ---------- 软件里发生的事 ----------
    def say(self, text: str, channel: str = "note", seconds: float = HOLD_S) -> None:
        if not text or not self.ctx.settings.pet_bubble:
            return
        self.text, self.channel = text, channel
        self._until = self.clock() + seconds

    def _on_event(self, name: str, payload: object) -> None:
        if not self.enabled:
            return
        data = payload if isinstance(payload, dict) else {}
        now = self.clock()
        if name in ("caption", "speaker_caption"):
            self.brain.caption(now, bool(data.get("final")))
        elif name == "published":
            channel = str(data.get("channel") or "mic")
            self.brain.translated(now, channel, 3.0)
            if channel == "mic":
                self.say(chatbox_text(self.ctx, data), channel)
            elif self.ctx.settings.pet_bubble_speaker:
                dst, src = str(data.get("dst") or ""), str(data.get("src") or "")
                self.say(f"{dst} ({src})" if src else dst, channel)
        elif name in ("chatbox_live", "chatbox_page"):
            self.say(str(data.get("text") or ""), "mic")
        elif name in ("untranslated", "error"):
            self.brain.error(now)

    def _on_state(self, state: dict) -> None:
        if self.enabled:
            self.brain.set_mic(state.get("phase") == "recording", self.clock(),
                               float(state.get("level") or 0.0))

    def _on_speaker(self, on: bool) -> None:
        self.brain.set_speaker(bool(on), self.clock())

    # ---------- 摆放 ----------
    def _layout(self) -> tuple[float, float, float]:
        """（画布宽几米, 画布中心往右, 画布中心低于视线）：设置里的位置指的是译译本身。"""
        s = self.ctx.settings
        width = s.vr_pet_size * CANVAS_W / PET_W
        rise = (CANVAS_H - PET_H) / 2 * width / CANVAS_W    # 画布中心比它高多少
        return width, s.vr_pet_x, s.vr_pet_drop - rise

    def hit(self, hmd: list, origin: Any, direction: Any) -> bool:
        """手柄是不是正指着译译（气泡不算）。"""
        if not self._shown:
            return False
        s = self.ctx.settings
        size = s.vr_pet_size * (HOVER_SLACK if self.hovered else 1.0)
        panel = geometry.Panel(
            geometry.compose(hmd, geometry.offset(s.vr_pet_x, -s.vr_pet_drop, -DISTANCE)),
            size, size * PET_H / PET_W)
        return panel.hit(origin, direction) is not None

    # ---------- 每帧 ----------
    def image(self, pose: Any, text: str, hovered: bool = False) -> QImage:
        image = QImage(CANVAS_W * SCALE, CANVAS_H * SCALE,
                       QImage.Format.Format_RGBA8888_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(SCALE, SCALE)
        grow = HOVER_SCALE if hovered else 1.0      # 脚底不动，往上长（画布下沿没有余量）
        art.draw(painter, QRectF((CANVAS_W - PET_W * grow) / 2, CANVAS_H - PET_H * grow,
                                 PET_W * grow, PET_H * grow), pose)
        if text:
            if self.bubble is None:
                self.bubble = PetBubble()
            bubble = self.bubble
            bubble.show_text(text, "", self.channel)
            bubble.tail_x = bubble.width() // 2
            at = QPoint((CANVAS_W - bubble.width()) // 2,
                        BUBBLE_H - bubble.height() + PET_H // 10)
            bubble.render(painter, at, QRegion(), QWidget.RenderFlag.DrawChildren)
        painter.end()
        return image

    def step(self) -> None:
        backend = self.backend
        if backend is None or not self.handle:
            return
        if not self.enabled:
            if self._shown:
                backend.set_visible(self.handle, False)
                self._shown = False
            return
        layout = self._layout()
        if layout != self._placed:
            width, side, drop = layout
            backend.place_on_head(self.handle, width, DISTANCE, drop, side)
            self._placed = layout
        now = self.clock()
        dt, self._ticked = now - self._ticked, now
        if now - self._drawn_at >= REFRESH_S:
            self.brain.tick(now, dt, Area(0, 0, 0, 0))
            self.brain.x = self.brain.y = 0.0
            text = self.text if now < self._until and self.ctx.settings.pet_bubble else ""
            key = (self.brain.pose(now), text, self.hovered)
            if key != self._drawn:
                self.submit(self.handle, "pet", self.image(*key))
                self._drawn = key
            self._drawn_at = now
        if not self._shown and self._drawn is not None:
            backend.set_visible(self.handle, True)
            self._shown = True

    def close(self) -> None:
        pairs: list[tuple[Any, Any]] = [(self.ctx.bridge.engine_event, self._on_event),
                                        (self.ctx.bridge.state, self._on_state)]
        if self.ctx.speaker is not None:
            pairs.append((self.ctx.speaker.listening_changed, self._on_speaker))
        for signal, slot in pairs:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        if self.bubble is not None:
            self.bubble.deleteLater()
            self.bubble = None
