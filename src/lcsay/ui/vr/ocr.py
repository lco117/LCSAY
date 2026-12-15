"""VR 里框选翻译：额头前扣住扳机 → 手柄指着拖一个细线框 → 译文贴在原文那面墙上。

流程（全在主线程，由 `VrController` 每帧驱动）：

1. `begin(hand)`：不抓图、不挡视线，只在眼前放一块全透明的板用来画线框。
2. 扣住扳机拖出选框、松开就定了。先把线框收掉，过一会儿再抓左右两眼的画面（免得抓进去）。
3. 抠出选区交给图像识别（后台线程），同时用两眼画面的错位算出文字所在墙面的远近和朝向。
4. 每段原文上盖一块和周围同色的底、写上译文，整张贴在墙面上，世界锁定。
   再做一次额头手势就收掉。
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

import numpy as np
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPolygonF, QTransform

from ... import zhconv
from ...i18n import tr
from ...vr import depth
from ...vr import frame as geometry
from ...vr.openvr_api import OCR_KEY, RESULT_KEY, TOOL_KEY
from ..context import AppContext

log = logging.getLogger("ui.vr.ocr")

IDLE, PICKING, CAPTURING, WORKING, SHOWING = "idle", "picking", "capturing", "working", "showing"
#: 画线框的那张图的宽度（像素）；拖框期间每次重画都要传
PICK_WIDTH = 1024
#: 线框立在眼前多远（米）
PICK_DISTANCE_M = 2.0
#: 选框最小边长（占线框板的比例），更小的当手滑
MIN_SPAN = 0.02
#: 抠出来的选区最少这么多像素
MIN_CROP_PX = 16
#: 选框期间最多这么久（秒），超时自动取消
PICK_TIMEOUT_S = 60.0
#: 线框收掉之后过这么久再抓图
CAPTURE_DELAY_S = 0.15
REDRAW_S = 1 / 30
#: 译文板每隔这么久重传一次：只传一回有时头显里不出画面
REFRESH_S = 1.0
#: 译文板长边的像素范围
RESULT_PIXELS = (512, 1600)
ACCENT = QColor(80, 200, 255)
OVERLAY, PANEL = "overlay", "panel"
#: 浮窗列表：像素宽、最高多少、立在多远、实际多宽（米）
PANEL_PIXELS = (640, 900)
PANEL_DISTANCE_M, PANEL_WIDTH_M = 1.3, 0.6
#: 浮窗跟头走时在头显前的位置（右、上、前，米）
PANEL_ON_HEAD = (0.36, -0.12, -1.2)
#: 结果下面那条按钮：像素大小、最远立在多远、每米距离对应多宽
TOOL_SIZE = (360, 80)
TOOL_DISTANCE_M, TOOL_WIDTH_PER_M = 1.1, 0.2
SWITCH, CLOSE = "switch", "close"
#: 离框选时站的地方超过这么远（水平，米）就算走开了
WALK_CLOSE_M = 1.0
FOLLOW_WALK_CLOSE_M = 2.5
#: 译文迟迟不齐时，最多多等这么久
TRANSLATE_WAIT_S = 60.0
#: 按文字定不出墙面时，把选区切成几条再比
DEPTH_STRIPS = 4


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
    bg: tuple[int, int, int] = (240, 240, 236)       # 原文周围的底色
    fg: tuple[int, int, int] = (24, 24, 24)          # 原文的字色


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


def block_colors(bgr: np.ndarray, block: Block) -> tuple[tuple[int, int, int],
                                                          tuple[int, int, int]]:
    """（底色, 字色）：底色取原文框外一圈的中位色，字色取框里和它差得最远的那批像素。"""
    rows, cols = bgr.shape[:2]
    x0, y0 = int(block.x * cols), int(block.y * rows)
    x1, y1 = int((block.x + block.w) * cols), int((block.y + block.h) * rows)
    pad = max(3, (y1 - y0) // 4)
    ox0, oy0 = max(0, x0 - pad), max(0, y0 - pad)
    ox1, oy1 = min(cols, x1 + pad), min(rows, y1 + pad)
    outer = bgr[oy0:oy1, ox0:ox1, :3].astype(np.float32)
    if outer.size == 0:
        return Block.bg, Block.fg
    ring = np.ones(outer.shape[:2], bool)
    ring[max(0, y0 - oy0):max(0, y1 - oy0), max(0, x0 - ox0):max(0, x1 - ox0)] = False
    around = outer[ring] if ring.any() else outer.reshape(-1, 3)
    back = np.median(around, axis=0)
    inner = bgr[max(0, y0):y1, max(0, x0):x1, :3].reshape(-1, 3).astype(np.float32)
    fore = back
    if len(inner):
        distance = np.abs(inner - back).sum(axis=1)
        fore = np.median(inner[distance >= np.percentile(distance, 88)], axis=0)
    weights = np.array((0.11, 0.59, 0.30))
    light = float(back @ weights)
    if abs(float(fore @ weights) - light) < 80:      # 取不出清楚的字色：按底色深浅给
        fore = np.full(3, 20.0 if light > 128 else 240.0)
    return ((int(back[2]), int(back[1]), int(back[0])),
            (int(fore[2]), int(fore[1]), int(fore[0])))


def paint_result(blocks: list[Block], width: int, height: int,
                 size: tuple[int, int] | None = None,
                 transform: QTransform | None = None) -> QImage:
    """透明底；译好的每段在原文位置盖一块同色底、写上译文。没译好的不画（露着原文）。

    `width, height` 是抓到的选区像素；`size`、`transform` 把每段的位置搬到贴墙的那张图上，
    字在那张图上横平竖直地画，也就顺着墙面。
    """
    image = QImage(*(size or (width, height)), QImage.Format.Format_RGBA8888)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    flags = int(Qt.TextFlag.TextWordWrap) | int(Qt.AlignmentFlag.AlignLeft) | int(
        Qt.AlignmentFlag.AlignVCenter)
    for block in blocks:
        if not block.done:
            continue
        text = block.translation
        box = QRectF(block.x * width, block.y * height, block.w * width, block.h * height)
        if transform is not None:
            box = _upright(transform, box)
        pad = max(3.0, box.height() * 0.12)
        rect = box.adjusted(-pad, -pad, pad, pad)
        font = QFont()
        pixels = _fit(painter, font, text, rect.adjusted(pad, 0, -pad, 0), flags,
                      max(14, int(box.height() * 0.9)))
        font.setPixelSize(pixels)
        painter.setFont(font)
        need = painter.boundingRect(rect.adjusted(pad, 0, -pad, 0), flags, text)
        if need.height() > rect.height():           # 最小字号也放不下：往下长
            rect.setHeight(need.height() + pad)
        painter.fillRect(rect, QColor(*block.bg))
        painter.setPen(QColor(*block.fg))
        painter.drawText(rect.adjusted(pad, 0, -pad, 0), flags, text)
    painter.end()
    return image


def _upright(transform: QTransform, box: QRectF) -> QRectF:
    """原文框经透视换算后是个歪四边形：取它的中心和两组对边的平均长度，摆正。"""
    a, b, c, d = (transform.map(p) for p in (box.topLeft(), box.topRight(),
                                             box.bottomRight(), box.bottomLeft()))
    width = (math.dist((a.x(), a.y()), (b.x(), b.y()))
             + math.dist((d.x(), d.y()), (c.x(), c.y()))) / 2
    height = (math.dist((a.x(), a.y()), (d.x(), d.y()))
              + math.dist((b.x(), b.y()), (c.x(), c.y()))) / 2
    out = QRectF(0, 0, width, height)
    out.moveCenter(QPointF((a.x() + b.x() + c.x() + d.x()) / 4,
                           (a.y() + b.y() + c.y() + d.y()) / 4))
    return out


def paint_list(blocks: list[Block]) -> QImage:
    """浮窗：每段一条，上面小字原文、下面大字译文；装不下就整体缩字号。"""
    width, limit = PANEL_PIXELS
    pad = 22
    flags = int(Qt.TextFlag.TextWordWrap) | int(Qt.AlignmentFlag.AlignLeft)
    probe = QImage(1, 1, QImage.Format.Format_RGBA8888)
    painter = QPainter(probe)
    size = 28
    while True:
        small, large = QFont(), QFont()
        small.setPixelSize(max(11, size * 2 // 3))
        large.setPixelSize(size)
        rows, total = [], float(pad)
        for block in blocks:
            for font, text, color in (
                    (small, block.source, QColor(150, 158, 172)),
                    (large, block.translation if block.done else "…", QColor(245, 247, 250))):
                painter.setFont(font)
                need = painter.boundingRect(QRectF(0, 0, width - 2 * pad, 10000), flags, text)
                rows.append((font, text, color, total, need.height()))
                total += need.height() + 2
            total += size // 2
        total += pad - size // 2
        if total <= limit or size <= 14:
            break
        size -= 2
    painter.end()
    image = QImage(width, min(limit, max(80, round(total))), QImage.Format.Format_RGBA8888)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(18, 20, 26, 225))
    painter.drawRoundedRect(QRectF(image.rect()), 18, 18)
    for font, text, color, top, height in rows:
        painter.setFont(font)
        painter.setPen(color)
        painter.drawText(QRectF(pad, top, width - 2 * pad, height), flags, text)
    painter.end()
    return image


def paint_tool(switch_label: str, close_label: str, hover: str) -> QImage:
    image = QImage(*TOOL_SIZE, QImage.Format.Format_RGBA8888)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    font = QFont()
    font.setPixelSize(30)
    painter.setFont(font)
    half = TOOL_SIZE[0] / 2
    for index, (key, label) in enumerate(((SWITCH, switch_label), (CLOSE, close_label))):
        rect = QRectF(index * half + 6, 8, half - 12, TOOL_SIZE[1] - 16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(ACCENT if hover == key else QColor(18, 20, 26, 225))
        painter.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        painter.setPen(QColor(12, 14, 20) if hover == key else QColor(245, 247, 250))
        font.setPixelSize(30)
        painter.setFont(font)
        while font.pixelSize() > 14 and painter.fontMetrics().horizontalAdvance(label) > rect.width() - 16:  # noqa: E501
            font.setPixelSize(font.pixelSize() - 2)
            painter.setFont(font)
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), label)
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
        self.panel: geometry.Panel | None = None        # 画线框的板
        self.blocks: list[Block] = []
        self.note = ""
        self._pick_handle = 0
        self._result_handle = 0
        self._tool_handle = 0
        self._tool: geometry.Panel | None = None     # 按钮条（跟头时是相对头显的）
        self._tool_on_head = False
        self._tool_hover = ""
        self._tool_sent_at = 0.0
        self._pulled: dict[str, bool] = {}
        self._view = OVERLAY
        self._follow = False
        self._head = (0.0, 0.0, 0.0)            # 抓图那一刻头在哪
        self._plane: tuple[float, float, float] | None = None
        self._source_size = (0, 0)              # 抓到的选区像素
        self._crop_size = (0, 0)
        self._result_size = (0, 0)
        self._transform: QTransform | None = None
        self._result_image: QImage | None = None
        self._sent_at = 0.0
        self._shot: geometry.EyeShot | None = None
        self._corners: list[tuple[float, float]] = []   # 选区在画面里的四个角
        self._armed = False                     # 触发手势的那次扳机要先松开
        self._anchor: tuple[float, float] | None = None
        self._cursor: tuple[float, float] | None = None
        self._dirty = False
        self._drawn_at = 0.0
        self._began_at = 0.0
        self._capture_at = 0.0
        self._registered = False
        self._close_at = 0.0                    # 到点自己关
        self._board: geometry.Panel | None = None    # 结果板（指着它时不关）
        self._board_on_head = False
        ctx.bridge.engine_event.connect(self._on_event)

    # ---------- 连接 ----------
    @property
    def view(self) -> str:
        return PANEL if str(getattr(self.ctx.settings, "vr_ocr_view", "")) == PANEL else OVERLAY

    @property
    def picking(self) -> bool:
        return self.state in (PICKING, CAPTURING)

    def attach(self, backend: Any, uploader: Any) -> None:
        self.backend, self.uploader = backend, uploader
        self._pick_handle = backend.create_overlay(OCR_KEY, "LCSAY OCR")
        self._result_handle = backend.create_overlay(RESULT_KEY, "LCSAY OCR result")
        backend.set_sort_order(self._pick_handle, 10)
        backend.set_sort_order(self._result_handle, 11)
        self._tool_handle = backend.create_overlay(TOOL_KEY, "LCSAY OCR buttons")
        backend.set_sort_order(self._tool_handle, 12)
        self._register()

    def detach(self) -> None:
        """断开 SteamVR：叠加层随连接一起没了，状态清空。"""
        self.backend = self.uploader = None
        self._pick_handle = self._result_handle = self._tool_handle = 0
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
        """发布线程里调：只认自己的，投回主线程。

        引擎送到出口的字段只有 src / token / line 几样（见 `_send_chatbox`），
        第几次框选、第几段只能编在 token 里。
        """
        token = str((meta or {}).get("token") or "")
        if not token.startswith("vr"):
            return
        take, _, index = token[2:].partition(":")
        if take.isdigit() and index.isdigit():
            self.ctx.bridge.post("vr_ocr_pin", {"text": text, "meta": {
                "vr": int(take), "vr_index": int(index)}})

    # ---------- 手势入口 ----------
    def begin(self, hand: str) -> None:
        """额头前扣住了扳机：空闲时开始框选；框选中取消；有结果时收掉。"""
        if self.backend is None:
            return
        if self.state != IDLE:
            self._reset()
            return
        try:
            self._open_frame()
        except Exception as exc:                # noqa: BLE001
            log.warning("VR 框选打不开：%s", exc)
            self._reset()
            return
        self.hand = hand
        self.state = PICKING
        self._armed = False
        self._anchor = self._cursor = None
        self._began_at = self.clock()
        self._draw_pick()
        self.backend.set_visible(self._pick_handle, True)

    def _open_frame(self) -> None:
        """正对着头放一块视野那么大的透明板：线框画在它上面。放下之后不跟头走。"""
        backend = self.backend
        hmd, _hands = backend.poses()
        if hmd is None:
            raise RuntimeError("头显没有跟踪")
        _eye, (left, right, top, bottom) = backend.left_eye()
        matrix = geometry.compose(hmd, geometry.offset(0.0, 0.0, -PICK_DISTANCE_M))
        self.panel = geometry.Panel(matrix, PICK_DISTANCE_M * (right - left),
                                    PICK_DISTANCE_M * (bottom - top))
        backend.place_absolute(self._pick_handle, matrix, self.panel.width)

    def _grab_eye(self, right: bool) -> np.ndarray:
        backend, uploader = self.backend, self.uploader
        device = int(getattr(uploader.device, "value", uploader.device) or 0)
        view = backend.mirror_view(device, right)
        try:
            return np.ascontiguousarray(uploader.read_view(view))
        finally:
            backend.release_mirror(view)

    def _capture(self) -> tuple[np.ndarray, np.ndarray | None, float]:
        """（左眼画面, 对齐过的右眼灰度图, 瞳距）；右眼拿不到就是 None。"""
        backend = self.backend
        hmd, _hands = backend.poses()
        if hmd is None:
            raise RuntimeError("头显没有跟踪")
        eye, tangents = backend.left_eye()
        shot = geometry.EyeShot.from_poses(hmd, eye, tangents)
        self._head = (hmd[0][3], hmd[1][3], hmd[2][3])
        left = self._grab_eye(False)
        height, width = left.shape[:2]
        if geometry.eye_half(width, height, shot.aspect):
            width //= 2
            left = np.ascontiguousarray(left[:, :width])
        self._shot = shot
        self._corners = self._project_selection(shot, hmd)
        right, baseline = None, 0.0
        try:
            other, other_tan = backend.right_eye()
            baseline = float(other[0][3] - eye[0][3])
            parallel = all(abs(other[r][c] - eye[r][c]) < 0.02
                           for r in range(3) for c in range(3))
            if parallel and baseline > 0.03:
                pixels = self._grab_eye(True)
                if geometry.eye_half(pixels.shape[1], pixels.shape[0], shot.aspect):
                    pixels = pixels[:, pixels.shape[1] // 2:]
                right = depth.align_right(depth.gray(pixels), tangents, other_tan,
                                          width, height)
        except Exception as exc:                # noqa: BLE001 - 算不出远近就按固定距离贴
            log.info("取右眼画面失败：%s", exc)
        return left, right, baseline

    def _project_selection(self, shot: geometry.EyeShot,
                           hmd: list) -> list[tuple[float, float]]:
        """线框的四个角换到这张画面上（取它们的外接矩形）。"""
        assert self.panel is not None and self._anchor is not None and self._cursor is not None
        m, width, height = self.panel.matrix, self.panel.width, self.panel.height
        head = [row[3] for row in hmd]
        found = []
        for u in (self._anchor[0], self._cursor[0]):
            for v in (self._anchor[1], self._cursor[1]):
                point = [m[r][3] + m[r][0] * (u - 0.5) * width + m[r][1] * (0.5 - v) * height
                         for r in range(3)]
                found.append(geometry.project(shot, head, point))
        u0, u1 = (min(max(pick(u for u, _ in found), 0.0), 1.0) for pick in (min, max))
        v0, v1 = (min(max(pick(v for _, v in found), 0.0), 1.0) for pick in (min, max))
        return [(u0, v0), (u1, v0), (u1, v1), (u0, v1)]

    # ---------- 每帧 ----------
    def step(self, triggers: dict[str, bool]) -> None:
        if self.backend is None:
            return
        if self.state == SHOWING:
            self._show_step(triggers)
        elif self.state == CAPTURING:
            if self.clock() >= self._capture_at:
                self._start()
        elif self.state == PICKING:
            self._pick(triggers)

    def _show_step(self, triggers: dict[str, bool]) -> None:
        pulled = {hand for hand, on in triggers.items() if on and not self._pulled.get(hand)}
        self._pulled = dict(triggers)
        if self._expired():
            self._reset()
            return
        if self._tool is None:                  # 没认出文字之类：只有一句提示
            return
        follow = bool(self.ctx.settings.vr_ocr_panel_follow)
        if self.view != self._view or follow != self._follow:
            self._layout()                      # 按钮或设置页里换了显示方式
        hover, clicked = self._hover(pulled)
        if hover or self._pointing():           # 正在看：重新数
            self._keep(float(self.ctx.settings.ocr_auto_close_s))
        if clicked:
            self.backend.haptic(clicked, 0.08, 0.8)
            if hover == CLOSE:
                self._reset()
                return
            self.ctx.settings.vr_ocr_view = OVERLAY if self.view == PANEL else PANEL
            self.ctx.save_now()
            self._layout()
            return
        if hover != self._tool_hover or self.clock() - self._tool_sent_at >= REFRESH_S:
            self._tool_hover = hover
            self._draw_tool()
        if self._result_image is not None and self.clock() - self._sent_at >= REFRESH_S:
            self._send_result()

    def _keep(self, seconds: float) -> None:
        self._close_at = max(self._close_at, self.clock() + seconds)

    def _expired(self) -> bool:
        """看够时间了，或者人走开了。浮窗跟头走时走动不算。"""
        if not self.ctx.settings.ocr_auto_close:
            return False
        if self.clock() >= self._close_at:
            return True
        hmd, _hands = self.backend.poses()
        if hmd is None:
            return False
        walked = math.hypot(hmd[0][3] - self._head[0], hmd[2][3] - self._head[2])
        if self._view == PANEL and self._follow and self._tool is not None:
            return walked > FOLLOW_WALK_CLOSE_M     # 跟着头走的浮窗：只有真走远了才关
        return walked > WALK_CLOSE_M

    def _pointing(self) -> bool:
        board = self._board
        if board is None:
            return False
        if self._board_on_head:
            hmd, _hands = self.backend.poses()
            if hmd is None:
                return False
            board = geometry.Panel(geometry.compose(hmd, board.matrix), board.width, board.height)
        return any(board.hit(*geometry.pointer_ray(matrix)) is not None
                   for matrix in self.backend.aim_matrices().values() if matrix is not None)

    def _hover(self, pulled: set[str]) -> tuple[str, str]:
        """（指着哪个按钮, 刚在它上面扣扳机的那只手）。"""
        assert self._tool is not None
        panel = self._tool
        if self._tool_on_head:
            hmd, _hands = self.backend.poses()
            if hmd is None:
                return "", ""
            panel = geometry.Panel(geometry.compose(hmd, panel.matrix), panel.width, panel.height)
        hover = ""
        for hand, matrix in self.backend.aim_matrices().items():
            uv = None if matrix is None else panel.hit(*geometry.pointer_ray(matrix))
            if uv is None:
                continue
            hover = SWITCH if uv[0] < 0.5 else CLOSE
            if hand in pulled:
                return hover, hand
        return hover, ""

    def _pick(self, triggers: dict[str, bool]) -> None:
        if self.clock() - self._began_at > PICK_TIMEOUT_S:
            self._reset()
            return
        pressed = bool(triggers.get(self.hand))
        if not self._armed:
            self._armed = not pressed
            return
        uv = self._aim()
        if uv is not None and uv != self._cursor:
            self._cursor = uv
            self._dirty = True
        if pressed and self._anchor is None and uv is not None:
            self._anchor = uv
            self._dirty = True
        elif not pressed and self._anchor is not None:
            anchor, end = self._anchor, self._cursor
            if (end is not None and abs(end[0] - anchor[0]) >= MIN_SPAN
                    and abs(end[1] - anchor[1]) >= MIN_SPAN):
                self._release()
                return
            self._anchor = None                 # 手滑：接着框
            self._dirty = True
        if self._dirty and self.clock() - self._drawn_at >= REDRAW_S:
            self._draw_pick()

    def _release(self) -> None:
        """框定了：先收掉线框，过一会儿再抓图。"""
        self.backend.set_visible(self._pick_handle, False)
        self.backend.haptic(self.hand, 0.05, 0.6)
        self.state = CAPTURING
        self._capture_at = self.clock() + CAPTURE_DELAY_S
        for right in (False, True):             # 每只眼头一回取到的是旧画面或全黑
            try:
                self._grab_eye(right)
            except Exception as exc:            # noqa: BLE001
                log.debug("预取画面失败：%s", exc)

    def _aim(self) -> tuple[float, float] | None:
        matrix = self.backend.aim_matrices().get(self.hand)
        if matrix is None or self.panel is None:
            return None
        origin, direction = geometry.pointer_ray(matrix)
        return self.panel.hit(origin, direction)

    def _draw_pick(self) -> None:
        """只画线框、指着的点和一句状态；其余全透明。"""
        assert self.panel is not None
        width = PICK_WIDTH
        height = max(1, round(width * self.panel.height / self.panel.width))
        image = QImage(width, height, QImage.Format.Format_RGBA8888)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        box = None
        if self._anchor is not None and self._cursor is not None:
            box = _rect(self._anchor, self._cursor, width, height)
            painter.setPen(QPen(ACCENT, 3))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(box)
        if self.state == PICKING and self._cursor is not None:
            x, y = self._cursor[0] * width, self._cursor[1] * height
            painter.setPen(QPen(QColor(255, 255, 255), 2))
            painter.setBrush(ACCENT)
            painter.drawEllipse(QRectF(x - 5, y - 5, 10, 10))
        if self.note:
            font = QFont()
            font.setPixelSize(18)
            painter.setFont(font)
            metrics = painter.fontMetrics()
            pill = QRectF(0, 0, metrics.horizontalAdvance(self.note) + 28, metrics.height() + 10)
            pill.moveCenter(QRectF(box).center() if box is not None
                            else QRectF(0, 0, width, height).center())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(18, 20, 26, 220))
            painter.drawRoundedRect(pill, pill.height() / 2, pill.height() / 2)
            painter.setPen(QColor(245, 247, 250))
            painter.drawText(pill, int(Qt.AlignmentFlag.AlignCenter), self.note)
        painter.end()
        self.submit(self._pick_handle, "ocr", image)
        self._dirty = False
        self._drawn_at = self.clock()

    def _show_note(self, note: str) -> None:
        self.note = note
        self._draw_pick()
        self.backend.set_visible(self._pick_handle, True)

    # ---------- 识别 ----------
    def _start(self) -> None:
        try:
            frame, right, baseline = self._capture()
        except Exception as exc:                # noqa: BLE001
            log.warning("VR 框选抓画面失败：%s", exc)
            self._reset()
            return
        shot = self._shot
        assert shot is not None
        height, width = frame.shape[:2]
        (u0, v0), _, (u1, v1), _ = self._corners
        x0, y0 = round(u0 * width), round(v0 * height)
        x1, y1 = round(u1 * width), round(v1 * height)
        if x1 - x0 < MIN_CROP_PX or y1 - y0 < MIN_CROP_PX:
            self._reset()
            return
        self.token += 1
        self.state = WORKING
        self.blocks = []
        self._show_note(tr("识别中…"))
        self._recognize(frame, (x0, y0, x1, y1), right, shot, baseline)

    def _recognize(self, frame: np.ndarray, box: tuple[int, int, int, int],
                   right: np.ndarray | None, shot: geometry.EyeShot, baseline: float) -> None:
        engine, post, token = self.ctx.engine, self.ctx.bridge.post, self.token
        x0, y0, x1, y1 = box
        crop = np.ascontiguousarray(frame[y0:y1, x0:x1])
        size = (x1 - x0, y1 - y0)
        if engine is None:
            post("vr_ocr_done", {"token": token, "error": "识别引擎没有就绪"})
            return

        def work() -> None:
            try:
                result = engine.ocr_once(frame=crop)
            except Exception as exc:            # noqa: BLE001
                result = {"ok": False, "error": str(exc)}
            blocks = result.get("blocks") or []
            plane = None
            if right is not None and blocks:
                try:
                    plane = _surface(frame, right, shot, baseline, box, blocks)
                except Exception as exc:        # noqa: BLE001
                    log.info("算文字远近失败：%s", exc)
            colors = [block_colors(crop, b) for b in layout_blocks(blocks, *size)]
            post("vr_ocr_done", {"token": token, "size": size, "plane": plane,
                                 "colors": colors,
                                 "error": None if result.get("ok") else str(
                                     result.get("error") or "识别失败"),
                                 "blocks": blocks, "ms": result.get("ms")})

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
                if all(b.done for b in self.blocks):    # 出齐了，从这会儿开始数
                    self._close_at = self.clock() + float(self.ctx.settings.ocr_auto_close_s)
                self._draw_result()

    def _on_done(self, data: dict) -> None:
        self.state = SHOWING
        self._close_at = self.clock() + float(self.ctx.settings.ocr_auto_close_s)
        error = data.get("error")
        if error:
            log.warning("VR 框选识别失败：%s", error)
            self._show_note(tr("识别失败：{err}", err=str(error)[:60]))
            return
        width, height = data.get("size") or (0, 0)
        source_lang = self.ctx.settings.ocr_source_lang
        found = [dict(item, text=zhconv.for_recognized(str(item.get("text") or ""), source_lang))
                 for item in data.get("blocks") or []]
        self.blocks = layout_blocks(found, int(width), int(height))
        for block, (bg, fg) in zip(self.blocks, data.get("colors") or [], strict=False):
            block.bg, block.fg = bg, fg
        log.info("VR 框选：%d 段 / %s ms", len(self.blocks), data.get("ms"))
        if not self.blocks:
            self._show_note(tr("这一块没认出文字"))
            return
        self._keep(float(self.ctx.settings.ocr_auto_close_s) + TRANSLATE_WAIT_S)
        self._source_size = (int(width), int(height))
        self._plane = data.get("plane")
        self.note = tr("翻译中…")
        self._draw_pick()
        self.backend.set_visible(self._pick_handle, True)
        self._pulled = {}
        self._layout()
        engine = self.ctx.engine
        if engine is None:
            return
        self._register()
        for index, block in enumerate(self.blocks):
            try:
                engine.feed_sentence(block.source, None, channel="ocr",
                                     meta={"token": f"vr{self.token}:{index}"})
            except Exception as exc:            # noqa: BLE001
                log.info("VR 框选投递翻译失败：%s", exc)

    def _place_result(self, crop: tuple[int, int],
                      plane: tuple[float, float, float] | None) -> None:
        """把结果板贴到文字那面墙上；算不出来就正对着人放在固定距离。"""
        shot = self._shot
        assert shot is not None
        fixed = (0.0, 0.0, 1 / geometry.DISTANCE_M)
        placed = geometry.surface_panel(shot, plane or fixed, self._corners)
        if placed is None:
            plane = None
            placed = geometry.surface_panel(shot, fixed, self._corners)
        assert placed is not None
        panel, uv = placed
        log.info("VR 框选：贴在 %.1f 米处%s",
                 1 / max(1e-6, (plane or fixed)[2]), "" if plane else "（没算出远近）")
        low, high = RESULT_PIXELS
        scale = min(high, max(low, max(crop))) / max(panel.width, panel.height)
        size = (max(16, round(panel.width * scale)), max(16, round(panel.height * scale)))
        source = QPolygonF([QPointF(0, 0), QPointF(crop[0], 0), QPointF(*crop),
                            QPointF(0, crop[1])])
        target = QPolygonF([QPointF(u * size[0], v * size[1]) for u, v in uv])
        self._crop_size, self._result_size = crop, size
        self._transform = cast(QTransform, QTransform.quadToQuad(source, target))
        self.backend.place_absolute(self._result_handle, panel.matrix, panel.width)
        self._board, self._board_on_head = panel, False

    def _layout(self) -> None:
        """按现在的显示方式摆结果和按钮（识别完时、以及换方式时）。"""
        shot = self._shot
        assert shot is not None
        self._view = self.view
        self._follow = bool(self.ctx.settings.vr_ocr_panel_follow)
        self._tool_on_head = False
        if self._view == OVERLAY:
            self._place_result(self._source_size, self._plane)
            (u0, _), _, (u1, v1), _ = self._corners
            self._place_tool(self._direction((u0 + u1) / 2, v1, below=0.07))
            if not any(b.done for b in self.blocks):    # 还没译文：露着原文
                self._result_image = None
                self.backend.set_visible(self._result_handle, False)
                self._draw_tool()
                return
        self._draw_result()

    def _direction(self, u: float, v: float, below: float = 0.0,
                   right: float = 0.0) -> tuple[float, float, float]:
        """画面里 (u, v) 那个方向（可再往下、往右偏一点正切），眼睛本地系。"""
        shot = self._shot
        assert shot is not None
        tx = shot.left + u * (shot.right - shot.left) + right
        ty = -(shot.top + v * (shot.bottom - shot.top)) - below
        return tx, ty, -1.0

    def _world(self, direction: tuple[float, float, float],
               distance: float) -> list[list[float]]:
        """沿抓图时的某个方向走 `distance` 米处，立一块面朝人的板。"""
        assert self._shot is not None
        eye = self._shot.eye
        length = math.sqrt(sum(v * v for v in direction))
        point = [self._head[r] + sum(eye[r][c] * direction[c] for c in range(3))
                 * distance / length for r in range(3)]
        return geometry.facing(self._head, point)

    def _place_tool(self, direction: tuple[float, float, float]) -> None:
        text = 1 / self._plane[2] if self._plane and self._plane[2] > 0 else geometry.DISTANCE_M
        distance = min(TOOL_DISTANCE_M, max(0.4, text * 0.85))
        width = TOOL_WIDTH_PER_M * distance
        matrix = self._world(direction, distance)
        self._tool = geometry.Panel(matrix, width, width * TOOL_SIZE[1] / TOOL_SIZE[0])
        self.backend.place_absolute(self._tool_handle, matrix, width)

    def _place_panel(self, height_px: int) -> None:
        """浮窗列表和它下面的按钮：跟头走，或停在选区右边（出了视野就往回收）。"""
        height = PANEL_WIDTH_M * height_px / PANEL_PIXELS[0]
        width = TOOL_WIDTH_PER_M * PANEL_DISTANCE_M
        tool_height = width * TOOL_SIZE[1] / TOOL_SIZE[0]
        if self._follow:
            x, y, z = PANEL_ON_HEAD
            self.backend.place_on_head_at(self._result_handle, geometry.offset(x, y, z),
                                          PANEL_WIDTH_M)
            self._board = geometry.Panel(geometry.offset(x, y, z), PANEL_WIDTH_M, height)
            self._board_on_head = True
            matrix = geometry.offset(x, y - height / 2 - tool_height, z)
            self._tool, self._tool_on_head = geometry.Panel(matrix, width, tool_height), True
            self.backend.place_on_head_at(self._tool_handle, matrix, width)
            return
        shot = self._shot
        assert shot is not None
        (_, v0), _, (u1, v1), _ = self._corners
        half = PANEL_WIDTH_M / 2 / PANEL_DISTANCE_M
        center = self._direction(u1, (v0 + v1) / 2, right=half + 0.04)
        if center[0] > 0.55:
            center = (0.55, center[1], -1.0)
        board = self._world(center, PANEL_DISTANCE_M)
        self.backend.place_absolute(self._result_handle, board, PANEL_WIDTH_M)
        self._board = geometry.Panel(board, PANEL_WIDTH_M, height)
        self._board_on_head = False
        drop = height / 2 / PANEL_DISTANCE_M + tool_height / PANEL_DISTANCE_M
        matrix = self._world((center[0], center[1] - drop, -1.0), PANEL_DISTANCE_M)
        self._tool = geometry.Panel(matrix, width, tool_height)
        self.backend.place_absolute(self._tool_handle, matrix, width)

    def _draw_tool(self) -> None:
        label = tr("贴回原文") if self._view == PANEL else tr("浮窗显示")
        self.submit(self._tool_handle, "ocr_tool",
                    paint_tool(label, tr("关闭"), self._tool_hover))
        self.backend.set_visible(self._tool_handle, True)
        self._tool_sent_at = self.clock()

    def _draw_result(self) -> None:
        if self.backend is None or not self._result_handle:
            return
        if self._view == PANEL:
            self._result_image = paint_list(self.blocks)
            self._place_panel(self._result_image.height())
        else:
            self._result_image = paint_result(self.blocks, *self._crop_size,
                                              size=self._result_size, transform=self._transform)
        self._send_result()
        self.backend.set_visible(self._result_handle, True)
        self._draw_tool()
        # 译文出来了（浮窗不用等，它自己写着原文）：线框和提示可以走了
        if self.note and (self._view == PANEL or any(b.done for b in self.blocks)):
            self.note = ""
            self.backend.set_visible(self._pick_handle, False)

    def _send_result(self) -> None:
        assert self._result_image is not None
        self.submit(self._result_handle, "ocr_result", self._result_image)
        self._sent_at = self.clock()

    # ---------- 收尾 ----------
    def _reset(self) -> None:
        backend = self.backend
        if backend is not None:
            for handle in (self._pick_handle, self._result_handle, self._tool_handle):
                if handle:
                    try:
                        backend.set_visible(handle, False)
                    except Exception as exc:    # noqa: BLE001
                        log.info("收起 VR 框选失败：%s", exc)
        self.state = IDLE
        self.token += 1                         # 还在路上的识别 / 译文都作废
        self.blocks = []
        self.note = ""
        self._result_image = self._shot = None
        self._tool = self._board = None
        self._tool_hover = ""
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


def _surface(frame: np.ndarray, right: np.ndarray, shot: geometry.EyeShot, baseline: float,
             box: tuple[int, int, int, int], blocks: list[dict]
             ) -> tuple[float, float, float] | None:
    """文字所在平面的系数（见 `vr.depth`）。后台线程里调。"""
    x0, y0 = box[0], box[1]
    boxes = [(x0 + int(b.get("x", 0)), y0 + int(b.get("y", 0)),
              x0 + int(b.get("x", 0) + b.get("w", 0)), y0 + int(b.get("y", 0) + b.get("h", 0)))
             for b in blocks]
    left, tangents = depth.gray(frame), (shot.left, shot.right, shot.top, shot.bottom)
    samples = depth.sample_depths(left, right, tangents, boxes, baseline)
    plane = depth.fit_plane(samples)
    if plane is None:                           # 字太少 / 认不准：整个选区切成横条再比
        x1, y1 = box[2], box[3]
        step = max(1, (y1 - y0) // DEPTH_STRIPS)
        strips = [(x0, y, x1, min(y1, y + step)) for y in range(y0, y1, step)]
        more = depth.sample_depths(left, right, tangents, strips, baseline)
        plane = depth.fit_plane(samples + more)
        log.info("VR 框选：文字处只对上 %d 个点，整块选区又对上 %d 个，%s",
                 len(samples), len(more), "定出了墙面" if plane else "还是定不出")
    return plane


def _rect(a: tuple[float, float], b: tuple[float, float], width: int, height: int) -> QRect:
    x0, x1 = sorted((round(a[0] * width), round(b[0] * width)))
    y0, y1 = sorted((round(a[1] * height), round(b[1] * height)))
    return QRect(x0, y0, max(1, x1 - x0), max(1, y1 - y0))
