"""VR 里的扬声器通道窗口：和桌面那个同一种聊天式字幕窗，画到图片上传给 SteamVR。

三种位置（设置 `vr_speaker_mode`）：
- wrist：挂在左手柄上，抬起左手看，放下就不挡
- head：跟着头，固定在视野右下
- world：固定在空间里，开启时（或点「叫到面前」）摆到视线正前方

窗口本身不上桌面屏幕（`WA_DontShowOnScreen`），内容走同一套事件；译文出口单独注册，
桌面窗口关着时这里也能收到。只在扬声器通道在听时显示。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QPoint, Qt
from PySide6.QtGui import QImage, QPainter

from ...i18n import tr
from ...vr import frame as geometry
from ...vr.openvr_api import SPEAKER_KEY
from ..context import AppContext
from ..pin_window import PinWindow
from ..pins import feed_pin, pin_style_from

log = logging.getLogger("ui.vr.speaker")

MODES = ("off", "wrist", "head", "world")
#: 两次传图至少隔这么久（秒）：字幕一直在变，没必要每帧都传
REFRESH_S = 0.2
RENDER_SCALE = 2
#: 逻辑尺寸（像素）：VR 里看的是这块面板，和桌面窗口的尺寸各管各的
PANEL_SIZE = (440, 300)
#: head：视野右下；world：正前方
HEAD_PLACE = (1.0, 0.25, 0.32)         # 距离、低于视线、往右
WORLD_PLACE = (1.0, 0.15)               # 距离、低于视线
APPEND_EVENT = "vr_pin_append"


class VrSpeakerPanel(QObject):
    def __init__(self, ctx: AppContext, submit: Callable[[int, str, QImage], None],
                 clock: Callable[[], float] = time.monotonic,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.submit = submit
        self.clock = clock
        self.backend: Any = None
        self.window: PinWindow | None = None
        self.handle = 0
        self.dirty = True
        self._shown = False
        self._placed_mode = ""
        self._drawn_at = 0.0
        self._registered = False
        ctx.bridge.engine_event.connect(self._on_event)
        if ctx.speaker is not None:
            ctx.speaker.listening_changed.connect(self._on_listening)

    @property
    def mode(self) -> str:
        mode = str(self.ctx.settings.vr_speaker_mode or "off")
        return mode if mode in MODES else "off"

    @property
    def listening(self) -> bool:
        speaker = self.ctx.speaker
        try:
            return bool(speaker is not None and speaker.active())
        except Exception:                       # noqa: BLE001
            return False

    # ---------- 连接 ----------
    def attach(self, backend: Any) -> None:
        self.backend = backend
        self.handle = backend.create_overlay(SPEAKER_KEY, "LCSAY speaker")
        self._shown = False
        self._placed_mode = ""
        self.dirty = True
        self.apply()

    def detach(self) -> None:
        self.backend = None
        self.handle = 0
        self._shown = False
        self._placed_mode = ""

    def apply(self) -> None:
        """设置变了：模式 / 宽度 / 样式。"""
        if self.mode == "off":
            self._drop_window()
        else:
            self._ensure_window()
            if self.window is not None:
                style = pin_style_from(self.ctx.settings)
                style.width, style.height = PANEL_SIZE
                if style.to_dict() != self.window.pin_style.to_dict():
                    self.window.apply_style(style)
                    self.window.resize(*PANEL_SIZE)
        self._placed_mode = ""                  # 下一帧重新摆
        self.dirty = True

    def recenter(self) -> None:
        """「叫到面前」：world 模式下重新摆到视线正前方。"""
        self._placed_mode = ""

    # ---------- 窗口 ----------
    def _ensure_window(self) -> None:
        if self.window is not None:
            return
        style = pin_style_from(self.ctx.settings)
        style.width, style.height = PANEL_SIZE
        try:
            window = PinWindow(self.ctx.tokens, title=tr("扬声器通道"), style=style)
        except Exception as exc:                # noqa: BLE001
            log.info("创建 VR 扬声器窗口失败：%s", exc)
            return
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.resize(*PANEL_SIZE)
        window.show()
        window.set_status(tr("识别中") if self.listening else tr("已暂停"))
        window.feed.rowsInserted.connect(self._touch)
        window.feed.dataChanged.connect(self._touch)
        window.feed.rowsRemoved.connect(self._touch)
        self.window = window
        self._register()

    def _drop_window(self) -> None:
        window, self.window = self.window, None
        self._unregister()
        if window is not None:
            window.destroy_window()

    def _touch(self, *_args: object) -> None:
        self.dirty = True

    def _register(self) -> None:
        engine = self.ctx.engine
        if engine is None or self._registered:
            return
        try:
            engine.router.register("speaker", self._on_pin_text)
            self._registered = True
        except Exception as exc:                # noqa: BLE001
            log.info("注册 VR 扬声器窗口出口失败：%s", exc)

    def _unregister(self) -> None:
        engine = self.ctx.engine
        if engine is None or not self._registered:
            return
        try:
            engine.router.unregister("speaker", self._on_pin_text)
        except Exception as exc:                # noqa: BLE001
            log.info("注销 VR 扬声器窗口出口失败：%s", exc)
        self._registered = False

    def _on_pin_text(self, text: str, meta: dict | None = None) -> None:
        """发布线程里调：只投事件。"""
        info = dict(meta or {})
        info.setdefault("ts", time.time())
        self.ctx.bridge.post(APPEND_EVENT, {"text": text, "meta": info})

    def _on_event(self, name: str, payload: object) -> None:
        if self.window is not None and feed_pin(self.window, name, payload, APPEND_EVENT):
            self.dirty = True

    def _on_listening(self, on: bool) -> None:
        if self.window is None:
            return
        self.window.set_status(tr("识别中") if on else tr("已暂停"))
        if not on:
            self.window.drop_caption()
        self.dirty = True

    def image(self) -> QImage:
        assert self.window is not None
        window = self.window
        image = QImage(window.width() * RENDER_SCALE, window.height() * RENDER_SCALE,
                       QImage.Format.Format_RGBA8888_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        try:
            painter.scale(RENDER_SCALE, RENDER_SCALE)
            window.render(painter, QPoint())
        finally:
            painter.end()
        return image

    # ---------- 每帧 ----------
    def step(self) -> None:
        backend = self.backend
        if backend is None or not self.handle:
            return
        visible = self.mode != "off" and self.window is not None and self.listening
        if visible and self._placed_mode != self.mode:
            if not self._place():
                visible = False
        if visible and self.dirty and self.clock() - self._drawn_at >= REFRESH_S:
            self.submit(self.handle, "speaker", self.image())
            self.dirty = False
            self._drawn_at = self.clock()
        if visible != self._shown:
            backend.set_visible(self.handle, visible)
            self._shown = visible

    def _place(self) -> bool:
        backend, mode = self.backend, self.mode
        width = float(self.ctx.settings.vr_speaker_width)
        if mode == "wrist":
            if not backend.place_on_hand(self.handle, "left", geometry.on_wrist(), width):
                return False
        elif mode == "head":
            distance, drop, side = HEAD_PLACE
            backend.place_on_head(self.handle, width, distance, drop, side)
        else:
            hmd, _hands = backend.poses()
            if hmd is None:
                return False
            distance, drop = WORLD_PLACE
            backend.place_absolute(self.handle, geometry.in_front(hmd, distance, drop), width)
        backend.set_alpha(self.handle, 1.0)
        self._placed_mode = mode
        return True

    def close(self) -> None:
        pairs: list[tuple[Any, Any]] = [(self.ctx.bridge.engine_event, self._on_event)]
        if self.ctx.speaker is not None:
            pairs.append((self.ctx.speaker.listening_changed, self._on_listening))
        for signal, slot in pairs:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._drop_window()
