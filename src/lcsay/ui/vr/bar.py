"""VR 悬浮条的内容：和桌面悬浮条同一套画法、同一套显隐规则，画到图片上。"""

from __future__ import annotations

import time
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QImage, QPainter

from ...ui_common import _OVERLAY_HOLD_S, OVERLAY_NOTE_S, phase_status
from ..context import AppContext
from ..overlay_bar import SIZES, paint_capsule
from ..theme import Tokens, tokens_for
from ..widgets.indicators import SILENT, bands_moved, smooth_bands

#: 纹理比逻辑尺寸大几倍：头显里要放大看
RENDER_SCALE = 3
_DOT_LEVEL = 0.03


class VrBar(QObject):
    """订阅引擎状态；`visible` 说该不该显示，`take_image()` 在内容变了时给一张新图。"""

    def __init__(self, ctx: AppContext, clock: Callable[[], float] = time.monotonic,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.clock = clock
        self.visible = False
        self.dirty = True
        self._caption = ("", "")
        self._draft = ""                    # 半句译文（边说边翻）
        self._status = "监听中"
        self._level = 0.0
        self._bands = SILENT
        self._idle_since: float | None = None
        ctx.bridge.state.connect(self.on_state)
        ctx.bridge.engine_event.connect(self._on_event)
        ctx.theme_changed.connect(self._invalidate)
        ctx.saved.connect(self._invalidate)

    def _invalidate(self, *_args: object) -> None:
        self.dirty = True

    def _tokens(self) -> Tokens:
        mode = (self.ctx.settings.overlay_theme or "auto").lower()
        return self.ctx.tokens if mode == "auto" else tokens_for(mode)

    def _hide(self) -> None:
        self.visible = False
        self._caption = ("", "")
        self._draft = ""
        self._level = 0.0
        self._bands = SILENT
        self._idle_since = None
        self.dirty = True

    def _show(self) -> None:
        if not self.visible:
            self.visible = True
            self.dirty = True

    def _on_event(self, name: str, payload: object) -> None:
        if (name not in ("caption", "partial_translation", "overlay_note")
                or not self.ctx.settings.vr_bar_enabled):
            return
        data = payload if isinstance(payload, dict) else {}
        if name == "overlay_note":
            self._caption = (str(data.get("text") or ""), "")
            self._idle_since = self.clock() + OVERLAY_NOTE_S
            self._show()
            self.dirty = True
            return
        if name == "partial_translation":
            if data.get("channel") != "mic":
                return
            self._draft = str(data.get("dst") or "").strip()
            caption = (self._draft, "")
        else:
            caption = (str(data.get("stable") or "").strip(),
                       str(data.get("tentative") or "").strip())
            if data.get("final") or caption == ("", ""):
                self._draft = ""
            elif self._draft:                   # 有半句译文时条上显示译文
                return
        if caption != self._caption:
            self._caption = caption
            self._show()
            self.dirty = True

    def on_state(self, state: dict) -> None:
        s = self.ctx.settings
        if not s.vr_enabled or not s.vr_bar_enabled:
            if self.visible:
                self._hide()
            return
        phase = state.get("phase")
        if phase in ("recording", "finalizing"):
            self._idle_since = None
            loading = bool(self.ctx.models is not None and self.ctx.models.loading)
            status = phase_status(state, loading)[0]
            if status != self._status:
                self._status = status
                self.dirty = True
            self._show()
            recording = phase == "recording"
            level = float(state.get("level") or 0.0) if recording else 0.0
            bands = smooth_bands(self._bands, state.get("spectrum") if recording else None)
            lit_changed = (level > _DOT_LEVEL) != (self._level > _DOT_LEVEL)
            self._level = level
            if lit_changed or bands_moved(self._bands, bands):
                self._bands = bands
                self.dirty = True
        elif self.visible:
            now = self.clock()
            if self._idle_since is None:
                self._idle_since = now
            elif now - self._idle_since >= _OVERLAY_HOLD_S:
                self._hide()

    def take_image(self) -> QImage | None:
        """内容变过就画一张返回，否则 None。"""
        if not self.dirty or not self.visible:
            return None
        self.dirty = False
        size = self.ctx.settings.overlay_size
        size = size if size in SIZES else "medium"
        spec = SIZES[size]
        image = QImage(int(spec["w"]) * RENDER_SCALE, int(spec["h"]) * RENDER_SCALE,
                       QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.scale(RENDER_SCALE, RENDER_SCALE)
        paint_capsule(painter, self._tokens(), size, self._caption, self._status,
                      self._level, self._bands)
        painter.end()
        return image

    def close(self) -> None:
        ctx = self.ctx
        for signal, slot in ((ctx.bridge.state, self.on_state),
                             (ctx.bridge.engine_event, self._on_event),
                             (ctx.theme_changed, self._invalidate),
                             (ctx.saved, self._invalidate)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
