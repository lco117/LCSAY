"""VR 里的扬声器通道窗口：和桌面那个同一种聊天式字幕窗，画到图片上传给 SteamVR。

四种位置（设置 `vr_speaker_mode`）：
- wrist：挂在左手柄上，抬起左手看，放下就不挡
- head：跟着头，固定在视野右下
- body：跟着人走和转身，低头抬头时不动
- world：固定在空间里，开启时（或点「叫到面前」）摆到视线正前方

打开 SteamVR 菜单后用激光指着窗口按住就能拖走，松手记住（设置 `vr_speaker_pose`，
每种位置各记各的：相对左手 / 头 / 身体，world 是房间里的绝对位置）。

窗口本身不上桌面屏幕（`WA_DontShowOnScreen`），内容走同一套事件；译文出口单独注册，
桌面窗口关着时这里也能收到。扬声器通道在听、或 SteamVR 菜单开着时显示。
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QImage, QPainter

from ...i18n import tr
from ...vr import frame as geometry
from ...vr.openvr_api import SPEAKER_KEY
from ..context import AppContext
from ..pin_window import PinWindow
from ..pins import feed_pin, pin_style_from
from ..subtitle import SubtitleStore, preview_entries
from ..subtitle_motion import SubtitleMotion
from ..subtitle_paint import BlockCache, Entry, SubtitleStyle

log = logging.getLogger("ui.vr.speaker")

MODES = ("off", "wrist", "head", "body", "world")
#: 两次传图至少隔这么久（秒）：字幕一直在变，没必要每帧都传
REFRESH_S = 0.2
MOVE_REFRESH_S = 1 / 30         # 字幕在滑动时画得勤一点，慢了看着一顿一顿
SHRINK_S = 1.5                  # 内容变少后，传上去的那块画面过这么久还是这么小才缩
RENDER_SCALE = 2
#: 逻辑尺寸（像素）：VR 里看的是这块面板，和桌面窗口的尺寸各管各的
PANEL_SIZE = (440, 300)
#: head：视野右下；world：正前方
HEAD_PLACE = (1.0, 0.25, 0.32)         # 距离、低于视线、往右
WORLD_PLACE = (1.0, 0.15)               # 距离、低于视线
BODY_PLACE = (1.0, 0.35, 0.35)         # 距离、低于视线、往右
#: body：头转开超过这么多度才跟过去（只是瞥一眼窗口时它不能跟着跑）
BODY_SLACK_DEG = 35.0
#: body：跟过去时每秒追上剩下角度的多少倍；追到几度以内就停
BODY_RATE = 4.0
BODY_SETTLE_DEG = 3.0
APPEND_EVENT = "vr_pin_append"
#: 刚换了显示位置：没在听也先亮这么久，让人看到它在哪
PREVIEW_S = 8.0
#: 比游戏里叫出的窗口（8）高：在那块窗口里换位置时，别被它整个挡住
SORT_ORDER = 9
#: 屏幕字幕样式：画布大小、跟头时的（距离、低于视线）、比聊天窗口宽几倍
SUBTITLE_SIZE = (900, 260)        # 句数多、字大时画布往上加高
SUBTITLE_MAX_H = 1200
SUBTITLE_PLACE = (1.0, 0.28)
SUBTITLE_WIDEN = 2.6
#: 裁画面时字幕外面留的边（逻辑像素），描边和圆角别被切到
CROP_PAD = 6
FULL = (0.0, 0.0, 1.0)             # 整张画布：不偏移、不缩窄


def spot_offset(spot: str, drop: float, side: float) -> tuple[float, float]:
    """九宫格的格子 → (低于视线, 往右)。tl/t/tr 在视线上方，l/r 与视线齐平，bl/b/br 在下方。"""
    row = -0.8 if spot.startswith("t") else (0.0 if spot in ("l", "r") else 1.0)
    column = -1.0 if spot.endswith("l") else (1.0 if spot.endswith("r") else 0.0)
    return (round(row * drop, 4), round(column * side, 4))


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
        self.board: SubtitleStore | None = None      # 屏幕字幕样式时用它，不建聊天窗口
        self._entries: list[Entry] = []
        #: 这张画面是从整张画布上裁出来的哪一块：(中心往右、往上各多少画布宽, 宽占画布多少)
        self._crop = FULL
        #: 和桌面字幕窗同一套动法：每句滑到位，实时句不缩高
        self.motion = SubtitleMotion()
        self._cache = BlockCache()          # 每块字幕画好存成图，动起来每帧只贴图
        self._motion_at = 0.0
        #: 传上去那一块画面的范围：变大立刻跟上，变小要等一会儿（范围一变整块就要重新摆，会跳）
        self._held: QRectF | None = None
        self._shrink_at = 0.0
        self.handle = 0
        self.dirty = True
        self._shown = False
        self._placed_mode = ""
        self._drawn_at = 0.0
        self._registered = False
        self._world: list[list[float]] | None = None    # world：还没拖过时记住摆在哪
        self._yaw: float | None = None                  # body：窗口现在朝哪
        self._turning = False
        self._yaw_at = 0.0
        self._grab_hand = ""
        self._grab_offset: list[list[float]] = []
        self._grab_world: list[list[float]] = []
        self._mode_seen = ""
        self._preview_until = 0.0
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
        backend.accept_pointer(self.handle)
        backend.set_sort_order(self.handle, SORT_ORDER)
        self._mode_seen = self.mode              # 连上时不算「刚换位置」
        self._grab_hand = ""
        self._shown = False
        self._placed_mode = ""
        self.dirty = True
        self.apply()

    def detach(self) -> None:
        self.backend = None
        self.handle = 0
        self._shown = False
        self._placed_mode = ""
        self._grab_hand = ""

    def apply(self) -> None:
        """设置变了：模式 / 宽度 / 样式。"""
        if self.mode != self._mode_seen:
            self._mode_seen = self.mode
            self._preview_until = self.clock() + PREVIEW_S
            self._world = None                  # 固定位置：按现在看的方向重新摆
        if self.mode == "off":
            self._drop_window()
        elif self.ctx.settings.speaker_view == "subtitle":
            if self.window is not None:
                self._drop_window()
            if self.board is None:
                self.board = SubtitleStore(self.clock, self)
                self._register()
        else:
            if self.board is not None:
                self._drop_window()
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
        self._world = None
        self._placed_mode = ""
        self._remember("world", None)

    def move_to_spot(self) -> None:
        """VR 页的九宫格换了格：忘掉拖过的头部位置，按新的格子重摆。"""
        poses = dict(self.ctx.settings.vr_speaker_pose)
        poses.pop("head", None)
        self.ctx.settings.vr_speaker_pose = poses
        self._placed_mode = ""
        self._preview_until = self.clock() + PREVIEW_S       # 没在听也亮一会儿，让人看到它挪到哪了
        self.dirty = True
        self.ctx.save_now()

    def reset_pose(self) -> None:
        """忘掉所有拖过的位置，回到默认摆法。"""
        self._world = self._yaw = None
        self._placed_mode = ""
        self.ctx.settings.vr_speaker_pose = {}
        self.ctx.save_now()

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
        board, self.board = self.board, None
        self._entries = []
        self._crop = FULL
        self.motion = SubtitleMotion()
        self._held = None
        if board is not None:
            board.deleteLater()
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

    def recall(self) -> bool:
        """「再看一眼刚才的字幕」。聊天窗口样式本来就留着历史，不用叫。"""
        if self.mode == "off" or self.board is None or not self.board.recall():
            return False
        self.dirty = True
        return True

    def _on_event(self, name: str, payload: object) -> None:
        target = self.board.feed if self.board is not None else self.window
        if target is not None and feed_pin(target, name, payload, APPEND_EVENT,
                                           mine=self.ctx.settings.speaker_show_mic):
            self.dirty = True

    def _on_listening(self, on: bool) -> None:
        if self.board is not None:
            if not on:
                self.board.feed.drop_caption()
            self.dirty = True
        if self.window is None:
            return
        self.window.set_status(tr("识别中") if on else tr("已暂停"))
        if not on:
            self.window.drop_caption()
        self.dirty = True

    def _canvas_height(self) -> int:
        """按「几句 × 字号」定画布高度，字幕一句句来去时画布不跟着变。"""
        s = self.ctx.settings
        per_line = s.subtitle_font_size * (
            2.9 if s.subtitle_show_source and s.subtitle_show_translation else 2.0)
        return int(max(SUBTITLE_SIZE[1], min(SUBTITLE_MAX_H, s.subtitle_lines * per_line)))

    def _retarget(self) -> None:
        """按现在的句子和样式算每一块的目标位置（装不下先丢旧的）。"""
        width, height = SUBTITLE_SIZE[0], self._canvas_height()
        style = SubtitleStyle.from_settings(self.ctx.settings)
        entries = list(self._entries)
        self.motion.floor_live(entries, width, style)
        while len(entries) > 1 and self.motion.content_height(entries, width, style) > height:
            entries.pop(0)                      # 画布装不下：先丢旧的
        self.motion.retarget(entries, width, height - 4, style)

    def _hold(self, used: QRectF) -> QRectF:
        """传上去的范围：只变大不立刻变小，免得它一变整块字幕重新摆放时跳一下。"""
        held, now = self._held, self.clock()
        if held is None or not held.contains(used):
            self._held = used if held is None else held.united(used)
            self._shrink_at = 0.0
        elif held == used:
            self._shrink_at = 0.0
        elif not self._shrink_at:
            self._shrink_at = now
        elif now - self._shrink_at >= SHRINK_S:
            self._held, self._shrink_at = used, 0.0
        return self._held or used

    def _subtitle_image(self) -> QImage:
        width, height = SUBTITLE_SIZE[0], self._canvas_height()
        style = SubtitleStyle.from_settings(self.ctx.settings)
        self._retarget()
        image = QImage(width * RENDER_SCALE, height * RENDER_SCALE,
                       QImage.Format.Format_RGBA8888_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        try:
            painter.scale(RENDER_SCALE, RENDER_SCALE)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            rects = [rect for _block, rect in self.motion.shown()]
            for block, rect, alpha in self.motion.drawn():
                self._cache.draw(painter, block, rect, style, RENDER_SCALE, alpha)
        finally:
            painter.end()
            self._cache.end_frame()
        # 只把有字幕的那一块传上去：激光按整张图的范围判定，留着空白会挡住手柄
        bounds = QRectF()
        for rect in rects:
            bounds = bounds.united(rect)
        used = bounds.adjusted(-CROP_PAD, -CROP_PAD, CROP_PAD, CROP_PAD)
        if used.isEmpty():
            self._held, self._shrink_at = None, 0.0
            self._crop = FULL
            return image
        crop = self._hold(used).toAlignedRect().intersected(QRect(0, 0, width, height))
        if crop.isEmpty():
            self._crop = FULL
            return image
        self._crop = ((crop.x() + crop.width() / 2 - width / 2) / width,
                      (height / 2 - crop.y() - crop.height() / 2) / width,
                      crop.width() / width)
        return image.copy(QRect(crop.x() * RENDER_SCALE, crop.y() * RENDER_SCALE,
                                crop.width() * RENDER_SCALE, crop.height() * RENDER_SCALE))

    def _update_entries(self, placing: bool) -> None:
        """字幕会自己过期：每帧对一下该显示哪几句，变了才重画。"""
        assert self.board is not None
        s = self.ctx.settings
        if self.ctx.speaker_preview:
            entries = preview_entries(s.subtitle_lines, s.subtitle_show_source,
                                      s.subtitle_show_time, self.ctx.preview_since,
                                      s.speaker_show_name, s.speaker_show_lang,
                                      s.subtitle_show_translation)
        else:
            entries = (self.board.entries(s.subtitle_show_source, s.subtitle_lines,
                                          s.subtitle_hold_s, s.subtitle_show_time,
                                          s.speaker_show_name, s.speaker_show_lang,
                                          s.subtitle_show_translation,
                                          show_spatial=bool(s.spatial_arrow),
                                          notes_only=not self.listening)
                       if self.listening or self.board.recalling else [])
        if not entries and placing:             # 菜单开着：给个能指着拖的东西
            entries = [Entry(tr("扬声器通道的字幕显示在这里"))]
        if entries != self._entries:
            self._entries = entries
            self._retarget()
            self.dirty = True

    def image(self) -> QImage:
        if self.board is not None:
            return self._subtitle_image()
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
        # 菜单开着、或刚换了位置时，没在听也显示（状态写着已暂停），否则找不到它在哪
        placing = backend.dashboard_open() or self.clock() < self._preview_until
        if self.board is not None:
            self._update_entries(placing)
        now = self.clock()
        dt, self._motion_at = now - self._motion_at, now
        moving = self.board is not None and self.motion.moving()
        if moving:                              # 句子在滑：往前走一步，并且画勤一点
            self.motion.step(dt)
            self.dirty = True
        elif self._shrink_at and now - self._shrink_at >= SHRINK_S:
            self.dirty = True                   # 该缩那块画面了
        shows = self.window is not None or bool(self._entries)
        preview = self.ctx.speaker_preview and self.board is not None
        recalling = self.board is not None and self.board.recalling
        visible = self.mode != "off" and shows and (
            self.listening or placing or preview or recalling)
        image = None
        if visible and self.dirty and self.clock() - self._drawn_at >= (
                MOVE_REFRESH_S if moving else REFRESH_S):
            crop = self._crop
            image = self.image()
            if self._crop != crop:
                self._placed_mode = ""          # 裁出来的块变了：大小和中心跟着重新摆
        if visible and self._placed_mode != self.mode and not self._place():
            visible = False
        self._pointer(backend, visible)
        if visible and not self._grab_hand and self.mode == "body":
            self._follow()
        if visible and image is not None:
            self.submit(self.handle, "speaker", image)
            self.dirty = False
            self._drawn_at = self.clock()
        if visible != self._shown:
            backend.set_visible(self.handle, visible)
            self._shown = visible

    # ---------- 摆放 ----------
    @property
    def width(self) -> float:
        width = float(self.ctx.settings.vr_speaker_width)
        return min(2.0, width * SUBTITLE_WIDEN) if self.board is not None else width

    @property
    def shown_width(self) -> float:
        """实际传上去那一块有多宽（米）。"""
        return self.width * self._crop[2]

    def _cropped(self, matrix: list[list[float]]) -> list[list[float]]:
        """整张画布的位姿 → 裁出来那一块的位姿。记住的位置一律按整张画布算。"""
        right, up, _width = self._crop
        return geometry.compose(matrix, geometry.offset(right * self.width, up * self.width))

    def _saved(self, mode: str) -> list[list[float]] | None:
        flat = self.ctx.settings.vr_speaker_pose.get(mode)
        if not flat:
            return None
        matrix = [list(flat[i:i + 4]) for i in (0, 4, 8)]
        # 拖的时候手腕一拧整块就歪着，字的横笔全是锯齿；手腕上那种本来就跟着手转
        return matrix if mode == "wrist" else geometry.level(matrix)

    def _remember(self, mode: str, matrix: list[list[float]] | None) -> None:
        poses = dict(self.ctx.settings.vr_speaker_pose)
        if matrix is None:
            if poses.pop(mode, None) is None:
                return
        else:
            poses[mode] = [round(float(v), 4) for row in matrix for v in row]
        self.ctx.settings.vr_speaker_pose = poses
        self.ctx.save_now()

    def _offset(self, mode: str) -> list[list[float]]:
        """窗口相对它的参照物（手 / 头 / 身体）在哪；拖过就用拖过的。"""
        saved = self._saved(mode)
        if saved:
            return saved
        if mode == "wrist":
            return geometry.on_wrist()
        distance, drop, side = self._default_place(mode)
        return geometry.offset(side, -drop, -distance)

    def _default_place(self, mode: str) -> tuple[float, float, float]:
        """(距离、低于视线、往右)。字幕放正中偏下，聊天窗口放右下。"""
        if self.board is not None:
            # 画布往上加高时中心跟着抬，字幕的底边留在原处
            distance, drop = SUBTITLE_PLACE
            extra = (self._canvas_height() - SUBTITLE_SIZE[1]) / 2
            return (distance, drop - extra * self.width / SUBTITLE_SIZE[0], 0.0)
        if mode == "head":
            distance, drop, side = HEAD_PLACE
            spot = str(self.ctx.settings.vr_speaker_spot or "br")
            return (distance, *spot_offset(spot, drop, side))
        return BODY_PLACE

    def _anchor(self, mode: str) -> list[list[float]] | None:
        """参照物现在在房间里的位姿；world 就是房间本身。"""
        if mode == "world":
            return geometry.offset()
        if mode == "wrist":
            return self.backend.hand_matrices().get("left")
        hmd, _hands = self.backend.poses()
        if hmd is None or mode == "head":
            return hmd
        if self._yaw is None:
            self._yaw = geometry.yaw_of(hmd)
        return geometry.yaw_frame([row[3] for row in hmd], self._yaw)

    def _current(self, mode: str) -> list[list[float]] | None:
        """窗口现在在房间里的位姿。"""
        if mode == "world":
            return self._saved(mode) or self._world
        anchor = self._anchor(mode)
        return None if anchor is None else geometry.compose(anchor, self._offset(mode))

    def _place(self) -> bool:
        backend, mode = self.backend, self.mode
        if mode == "wrist":
            if not backend.place_on_hand(self.handle, "left", self._cropped(self._offset(mode)),
                                         self.shown_width):
                return False
        elif mode == "head":
            backend.place_on_head_at(self.handle, self._cropped(self._offset(mode)),
                                     self.shown_width)
        else:
            if mode == "world" and not self._saved(mode) and self._world is None:
                hmd, _hands = backend.poses()
                if hmd is None:
                    return False
                distance, drop = WORLD_PLACE
                self._world = geometry.in_front(hmd, distance, drop)
            matrix = self._current(mode)
            if matrix is None:
                return False
            backend.place_absolute(self.handle, self._cropped(matrix), self.shown_width)
        backend.set_alpha(self.handle, 1.0)
        self._placed_mode = mode
        return True

    def _follow(self) -> None:
        """body：位置一直跟着人；朝向只在头转开够多之后才慢慢追过去。"""
        hmd, _hands = self.backend.poses()
        if hmd is None:
            return
        now = self.clock()
        elapsed, self._yaw_at = min(0.1, max(0.0, now - self._yaw_at)), now
        head = geometry.yaw_of(hmd)
        if self._yaw is None:
            self._yaw = head
        diff = (head - self._yaw + math.pi) % (2 * math.pi) - math.pi
        if abs(diff) > math.radians(BODY_SLACK_DEG):
            self._turning = True
        if self._turning:
            self._yaw += diff * min(1.0, elapsed * BODY_RATE)
            self._turning = abs(diff) > math.radians(BODY_SETTLE_DEG)
        matrix = self._current("body")
        if matrix is not None:
            self.backend.place_absolute(self.handle, self._cropped(matrix), self.shown_width)

    # ---------- 拖动 ----------
    def _pointer(self, backend: Any, visible: bool) -> None:
        for event in backend.events(self.handle):
            if event[0] == "down" and visible:
                self._grab()
            elif event[0] == "up":
                self._drop()
        if not self._grab_hand:
            return
        if not visible or not backend.dashboard_open():    # 菜单关了收不到松开
            self._drop()
            return
        hand = backend.hand_matrices().get(self._grab_hand)
        if hand is not None:
            self._grab_world = geometry.compose(hand, self._grab_offset)
            backend.place_absolute(self.handle, self._cropped(self._grab_world),
                                   self.shown_width)

    def _grab(self) -> None:
        """按下了：哪只手正指着窗口，就让窗口跟着那只手走。"""
        world = self._current(self.mode)
        if world is None:
            return
        center = self._cropped(world)
        best, hand_name = math.cos(math.radians(45)), ""
        for name, matrix in self.backend.aim_matrices().items():
            if matrix is None or (self.mode == "wrist" and name == "left"):
                continue                        # 挂在左手上的窗口只能用右手拖
            origin, aim = geometry.pointer_ray(matrix)
            to = [center[i][3] - origin[i] for i in range(3)]
            length = math.sqrt(sum(v * v for v in to)) or 1.0
            score = sum(aim[i] * to[i] for i in range(3)) / length
            if score > best:
                best, hand_name = score, name
        hand_matrix = self.backend.hand_matrices().get(hand_name)    # 跟着手柄走，不是跟射线
        if hand_matrix is None:
            return
        self._grab_hand = hand_name
        self._grab_offset = geometry.compose(geometry.invert(hand_matrix), world)
        self._grab_world = world

    def _drop(self) -> None:
        """松手：换算成相对参照物的位置记下来。"""
        if not self._grab_hand:
            return
        self._grab_hand = ""
        mode = self.mode
        if mode == "off" or self.backend is None:
            return
        anchor = self._anchor(mode)
        self._placed_mode = ""
        if anchor is not None:
            self._remember(mode, geometry.compose(geometry.invert(anchor), self._grab_world))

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
