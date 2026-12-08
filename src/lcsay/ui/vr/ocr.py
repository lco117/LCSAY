"""VR 里框选翻译：额头前扣扳机 → 画面定格 → 手柄激光拖一个框 → 译文贴回原文的位置。

流程（全在主线程，由 `VrController` 每帧驱动）：

1. `begin(hand)`：读回左眼此刻的画面，记下左眼位姿和视锥，在眼前立一块正好盖住视野的
   板显示这张定格图（变暗）。
2. 每帧 `step()`：用那只手柄的指向打到板上，扣住扳机拖出选框、松开就定了。
3. 抠出选区交给图像识别（后台线程），识别出的每一段按它在图上的位置排好，
   各自送去翻译（走 `ocr` 通道，令牌带 `vr` 前缀，桌面的图像识别窗口不会收）。
4. 结果板只盖住选区那一块，世界锁定：转头它留在原处。再做一次额头手势就收掉。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

from ... import zhconv
from ...i18n import tr
from ...vr import frame as geometry
from ...vr.openvr_api import OCR_KEY, RESULT_KEY
from ..context import AppContext

log = logging.getLogger("ui.vr.ocr")

IDLE, PICKING, WORKING, SHOWING = "idle", "picking", "working", "showing"
#: 定格图传给 SteamVR 时的宽度（像素）；选框期间每次重画都要传，别太大
PREVIEW_WIDTH = 1280
#: 选框最小边长（占画面的比例），更小的当手滑
MIN_SPAN = 0.02
#: 选框期间最多这么久（秒），超时自动取消
PICK_TIMEOUT_S = 60.0
REDRAW_S = 1 / 30
#: 激光往下压的角度：手柄的「正前方」比人手感觉的要偏上
POINTER_TILT_DEG = 15.0
DIM = 0.45
ACCENT = QColor(80, 160, 255)


@dataclass
class Block:
    """识别出的一段：位置是选区里的 0..1 比例。"""

    x: float
    y: float
    w: float
    h: float
    source: str
    translation: str = ""
    done: bool = False


def _to_qimage(bgr: np.ndarray) -> QImage:
    rgb = np.ascontiguousarray(bgr[..., ::-1])
    height, width = rgb.shape[:2]
    return QImage(rgb.data, width, height, width * 3, QImage.Format.Format_RGB888).copy()


def layout_blocks(found: list[dict], width: int, height: int) -> list[Block]:
    """引擎给的 {text, x, y, w, h}（选区像素）→ 比例坐标的段落。"""
    blocks = []
    for item in found:
        text = str(item.get("text") or "").strip()
        if not text or width <= 0 or height <= 0:
            continue
        blocks.append(Block(float(item.get("x", 0)) / width, float(item.get("y", 0)) / height,
                            float(item.get("w", 0)) / width, float(item.get("h", 0)) / height,
                            text))
    return blocks


def paint_result(blocks: list[Block], width: int, height: int, note: str = "") -> QImage:
    """透明底；每段在它原来的位置盖一块深色底，写上译文（没到时先写灰色原文）。"""
    image = QImage(width, height, QImage.Format.Format_RGBA8888)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    flags = int(Qt.TextFlag.TextWordWrap) | int(Qt.AlignmentFlag.AlignLeft) | int(
        Qt.AlignmentFlag.AlignVCenter)
    for block in blocks:
        text = block.translation if block.done else block.source
        pad = max(4.0, block.h * height * 0.12)
        rect = QRectF(block.x * width - pad, block.y * height - pad,
                      block.w * width + 2 * pad, block.h * height + 2 * pad)
        font = QFont()
        size = _fit(painter, font, text, rect.adjusted(pad, 0, -pad, 0), flags,
                    max(14, int(block.h * height * 0.9)))
        font.setPixelSize(size)
        painter.setFont(font)
        need = painter.boundingRect(rect.adjusted(pad, 0, -pad, 0), flags, text)
        if need.height() > rect.height():           # 最小字号也放不下：往下长
            rect.setHeight(need.height() + pad)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(18, 20, 26, 230))
        painter.drawRoundedRect(rect, pad, pad)
        painter.setPen(QColor(245, 247, 250) if block.done else QColor(170, 176, 186))
        painter.drawText(rect.adjusted(pad, 0, -pad, 0), flags, text)
    if note:
        font = QFont()
        font.setPixelSize(max(18, min(40, height // 10)))
        painter.setFont(font)
        metrics = painter.fontMetrics()
        box = QRectF(0, 0, metrics.horizontalAdvance(note) + 32, metrics.height() + 16)
        box.moveCenter(QRectF(0, 0, width, height).center())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(18, 20, 26, 230))
        painter.drawRoundedRect(box, box.height() / 2, box.height() / 2)
        painter.setPen(QColor(245, 247, 250))
        painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), note)
    painter.end()
    return image


def _fit(painter: QPainter, font: QFont, text: str, rect: QRectF, flags: int,
         start: int) -> int:
    """能装进 `rect` 的最大字号（不小于 12）。"""
    size = max(12, start)
    while size > 12:
        font.setPixelSize(size)
        painter.setFont(font)
        need = painter.boundingRect(rect, flags, text)
        if need.height() <= rect.height() and need.width() <= rect.width() + 1:
            break
        size -= max(1, size // 10)
    return max(12, size)


class VrOcr:
    """`backend`、`uploader` 由 `VrController` 连接时给；`submit(handle, key, image)` 换画面。"""

    def __init__(self, ctx: AppContext, submit: Callable[[int, str, QImage], None],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.ctx = ctx
        self.submit = submit
        self.clock = clock
        self.backend: Any = None
        self.uploader: Any = None
        self.state = IDLE
        self.token = 0
        self.hand = "right"
        self.shot: geometry.EyeShot | None = None
        self.panel: geometry.Panel | None = None
        self.frame: np.ndarray | None = None
        self.blocks: list[Block] = []
        self.note = ""
        self._pick_handle = 0
        self._result_handle = 0
        self._result_panel: geometry.Panel | None = None
        self._result_size = (0, 0)
        self._preview: QImage | None = None
        self._dimmed: QImage | None = None
        self._armed = False                     # 触发手势的那次扳机要先松开
        self._anchor: tuple[float, float] | None = None
        self._cursor: tuple[float, float] | None = None
        self._dirty = False
        self._drawn_at = 0.0
        self._began_at = 0.0
        self._registered = False
        ctx.bridge.engine_event.connect(self._on_event)

    # ---------- 连接 ----------
    @property
    def picking(self) -> bool:
        return self.state == PICKING

    def attach(self, backend: Any, uploader: Any) -> None:
        self.backend, self.uploader = backend, uploader
        self._pick_handle = backend.create_overlay(OCR_KEY, "LCSAY OCR")
        self._result_handle = backend.create_overlay(RESULT_KEY, "LCSAY OCR result")
        backend.set_sort_order(self._pick_handle, 10)
        backend.set_sort_order(self._result_handle, 11)
        self._register()

    def detach(self) -> None:
        """断开 SteamVR：叠加层随连接一起没了，状态清空。"""
        self.backend = self.uploader = None
        self._pick_handle = self._result_handle = 0
        self._reset()

    def _register(self) -> None:
        engine = self.ctx.engine
        if engine is None or self._registered:
            return
        try:
            engine.router.register("ocr", self._on_pin_text)
            self._registered = True
        except Exception as exc:                # noqa: BLE001
            log.info("注册 VR 框选翻译出口失败：%s", exc)

    def _on_pin_text(self, text: str, meta: dict | None = None) -> None:
        """发布线程里调：只认自己的，投回主线程。"""
        info = dict(meta or {})
        if "vr_index" in info:
            self.ctx.bridge.post("vr_ocr_pin", {"text": text, "meta": info})

    # ---------- 手势入口 ----------
    def begin(self, hand: str) -> None:
        """额头前扣了扳机：空闲时开始框选；框选中取消；有结果时收掉。"""
        if self.backend is None:
            return
        if self.state != IDLE:
            self._reset()
            return
        try:
            self._capture()
        except Exception as exc:                # noqa: BLE001
            log.warning("VR 框选抓画面失败：%s", exc)
            self._reset()
            return
        self.hand = hand
        self.state = PICKING
        self._armed = False
        self._anchor = self._cursor = None
        self._began_at = self.clock()
        self._dirty = True
        assert self.panel is not None
        self.backend.place_absolute(self._pick_handle, self.panel.matrix, self.panel.width)
        self._draw_pick()
        self.backend.set_visible(self._pick_handle, True)

    def _capture(self) -> None:
        backend, uploader = self.backend, self.uploader
        hmd, _hands = backend.poses()
        if hmd is None:
            raise RuntimeError("头显没有跟踪")
        eye, tangents = backend.left_eye()
        view = backend.mirror_view(int(getattr(uploader.device, "value", uploader.device) or 0))
        try:
            pixels = uploader.read_view(view)
        finally:
            backend.release_mirror(view)
        shot = geometry.EyeShot.from_poses(hmd, eye, tangents)
        height, width = pixels.shape[:2]
        if geometry.eye_half(width, height, shot.aspect):
            pixels = pixels[:, : width // 2]
        self.frame = np.ascontiguousarray(pixels)
        self.shot = shot
        self.panel = shot.panel()
        preview = _to_qimage(self.frame).scaled(
            PREVIEW_WIDTH, max(1, round(PREVIEW_WIDTH / shot.aspect)),
            Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self._preview = preview.convertToFormat(QImage.Format.Format_RGBA8888)
        dimmed = QImage(self._preview)
        painter = QPainter(dimmed)
        painter.fillRect(dimmed.rect(), QColor(0, 0, 0, round(255 * DIM)))
        painter.end()
        self._dimmed = dimmed

    # ---------- 每帧 ----------
    def step(self, triggers: dict[str, bool]) -> None:
        if self.state != PICKING or self.backend is None:
            return
        if self.clock() - self._began_at > PICK_TIMEOUT_S:
            self._reset()
            return
        pressed = bool(triggers.get(self.hand))
        if not self._armed:
            self._armed = not pressed
            return
        uv = self._aim()
        if uv != self._cursor:
            self._cursor = uv
            self._dirty = True
        if pressed and self._anchor is None and uv is not None:
            self._anchor = uv
            self._dirty = True
        elif not pressed and self._anchor is not None:
            anchor, self._anchor = self._anchor, None
            if uv is not None and self._finish(anchor, uv):
                return
            self._dirty = True
        if self._dirty and self.clock() - self._drawn_at >= REDRAW_S:
            self._draw_pick()

    def _aim(self) -> tuple[float, float] | None:
        matrix = self.backend.hand_matrices().get(self.hand)
        if matrix is None or self.panel is None:
            return None
        origin, direction = geometry.pointer_ray(matrix, POINTER_TILT_DEG)
        return self.panel.hit(origin, direction)

    def _draw_pick(self) -> None:
        if self._dimmed is None or self._preview is None:
            return
        image = QImage(self._dimmed)
        width, height = image.width(), image.height()
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._anchor is not None and self._cursor is not None:
            rect = _rect(self._anchor, self._cursor, width, height)
            painter.drawImage(rect, self._preview, rect)
            painter.setPen(QPen(ACCENT, max(3, width // 400)))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect)
        if self._cursor is not None:
            x, y = self._cursor[0] * width, self._cursor[1] * height
            radius = max(6, width // 160)
            painter.setPen(QPen(QColor(255, 255, 255), 2))
            painter.setBrush(ACCENT)
            painter.drawEllipse(QRectF(x - radius, y - radius, 2 * radius, 2 * radius))
        font = QFont()
        font.setPixelSize(max(20, height // 28))
        painter.setFont(font)
        hint = tr("扣住扳机拖一个框，松开就识别；额头前再扣一次扳机取消")
        metrics = painter.fontMetrics()
        box = QRectF(0, 0, metrics.horizontalAdvance(hint) + 40, metrics.height() + 20)
        box.moveCenter(QRectF(0, 0, width, height * 0.16).center())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(18, 20, 26, 220))
        painter.drawRoundedRect(box, box.height() / 2, box.height() / 2)
        painter.setPen(QColor(245, 247, 250))
        painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), hint)
        painter.end()
        self.submit(self._pick_handle, "ocr", image)
        self._dirty = False
        self._drawn_at = self.clock()

    # ---------- 识别 ----------
    def _finish(self, a: tuple[float, float], b: tuple[float, float]) -> bool:
        u0, u1 = sorted((a[0], b[0]))
        v0, v1 = sorted((a[1], b[1]))
        if u1 - u0 < MIN_SPAN or v1 - v0 < MIN_SPAN:
            return False                        # 手滑：接着框
        assert self.frame is not None and self.shot is not None
        height, width = self.frame.shape[:2]
        x0, y0 = round(u0 * width), round(v0 * height)
        x1, y1 = max(x0 + 1, round(u1 * width)), max(y0 + 1, round(v1 * height))
        crop = np.ascontiguousarray(self.frame[y0:y1, x0:x1])
        self.backend.set_visible(self._pick_handle, False)
        self.token += 1
        self.state = WORKING
        self.blocks = []
        self.note = tr("识别中…")
        self._result_panel = self.shot.panel(u0, v0, u1, v1)
        panel = self._result_panel
        long_side = 1600
        aspect = panel.width / max(1e-6, panel.height)
        self._result_size = ((long_side, max(64, round(long_side / aspect))) if aspect >= 1
                             else (max(64, round(long_side * aspect)), long_side))
        self.backend.place_absolute(self._result_handle, panel.matrix, panel.width)
        self._draw_result()
        self.backend.set_visible(self._result_handle, True)
        self.backend.haptic(self.hand, 0.05, 0.6)
        self._recognize(crop)
        return True

    def _recognize(self, crop: np.ndarray) -> None:
        engine, post, token = self.ctx.engine, self.ctx.bridge.post, self.token
        size = (crop.shape[1], crop.shape[0])
        if engine is None:
            post("vr_ocr_done", {"token": token, "error": "识别引擎没有就绪"})
            return

        def work() -> None:
            try:
                result = engine.ocr_once(frame=crop)
            except Exception as exc:            # noqa: BLE001
                result = {"ok": False, "error": str(exc)}
            post("vr_ocr_done", {"token": token, "size": size,
                                 "error": None if result.get("ok") else str(
                                     result.get("error") or "识别失败"),
                                 "blocks": result.get("blocks") or [],
                                 "ms": result.get("ms")})

        threading.Thread(target=work, name="vr-ocr", daemon=True).start()

    def _on_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name == "vr_ocr_done" and data.get("token") == self.token and self.state == WORKING:
            self._on_done(data)
        elif name == "vr_ocr_pin" and self.state == SHOWING:
            meta = dict(data.get("meta") or {})
            if meta.get("vr") != self.token:
                return                          # 上一次框选迟到的译文
            index = int(meta.get("vr_index", -1))
            if 0 <= index < len(self.blocks):
                block = self.blocks[index]
                block.translation = str(data.get("text") or "")
                block.done = True
                self._draw_result()

    def _on_done(self, data: dict) -> None:
        self.state = SHOWING
        error = data.get("error")
        if error:
            log.warning("VR 框选识别失败：%s", error)
            self.note = tr("识别失败：{err}", err=str(error)[:60])
            self._draw_result()
            return
        width, height = data.get("size") or (0, 0)
        source_lang = self.ctx.settings.ocr_source_lang
        found = [dict(item, text=zhconv.for_recognized(str(item.get("text") or ""), source_lang))
                 for item in data.get("blocks") or []]
        self.blocks = layout_blocks(found, int(width), int(height))
        self.note = "" if self.blocks else tr("这一块没认出文字")
        log.info("VR 框选：%d 段 / %s ms", len(self.blocks), data.get("ms"))
        self._draw_result()
        engine = self.ctx.engine
        if engine is None:
            return
        self._register()
        for index, block in enumerate(self.blocks):
            try:
                engine.feed_sentence(block.source, None, channel="ocr",
                                     meta={"token": f"vr{self.token}", "vr": self.token,
                                           "vr_index": index})
            except Exception as exc:            # noqa: BLE001
                log.info("VR 框选投递翻译失败：%s", exc)

    def _draw_result(self) -> None:
        if self.backend is None or not self._result_handle:
            return
        width, height = self._result_size
        self.submit(self._result_handle, "ocr_result",
                    paint_result(self.blocks, width, height, self.note))

    # ---------- 收尾 ----------
    def _reset(self) -> None:
        backend = self.backend
        if backend is not None:
            for handle in (self._pick_handle, self._result_handle):
                if handle:
                    try:
                        backend.set_visible(handle, False)
                    except Exception as exc:    # noqa: BLE001
                        log.info("收起 VR 框选失败：%s", exc)
        self.state = IDLE
        self.token += 1                         # 还在路上的识别 / 译文都作废
        self.blocks = []
        self.note = ""
        self.frame = None
        self._preview = self._dimmed = None
        self._anchor = self._cursor = None

    def close(self) -> None:
        try:
            self.ctx.bridge.engine_event.disconnect(self._on_event)
        except (RuntimeError, TypeError):
            pass
        engine = self.ctx.engine
        if engine is not None and self._registered:
            try:
                engine.router.unregister("ocr", self._on_pin_text)
            except Exception as exc:            # noqa: BLE001
                log.info("注销 VR 框选翻译出口失败：%s", exc)
        self._registered = False


def _rect(a: tuple[float, float], b: tuple[float, float], width: int, height: int) -> QRect:
    x0, x1 = sorted((round(a[0] * width), round(b[0] * width)))
    y0, y1 = sorted((round(a[1] * height), round(b[1] * height)))
    return QRect(x0, y0, max(1, x1 - x0), max(1, y1 - y0))
