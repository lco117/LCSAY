"""扬声器通道的「屏幕字幕」样式：像游戏里 NPC 说话，译文直接浮在画面中间偏下。

和聊天窗口是同一路数据（`feed_pin` 写进 `PinFeed`），只换画法：只画最近一两句，停几秒淡掉。
桌面是一扇点不到的透明小窗，VR 里把同样的画面传给 SteamVR（见 `vr/speaker.py`）。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import QWidget

from ..i18n import tr
from .context import AppContext
from .pin_window import PinFeed

log = logging.getLogger("ui.subtitle")

APPEND_EVENT = "subtitle_append"
#: 译文这么久还没到，先把原文顶上去，别让屏幕空着
WAIT_SOURCE_S = 4.0
MAX_WRAP = 3                   # 一句最多折几行，更长的只留末尾
TICK_MS = 200
PAD_X, PAD_Y, GAP = 14, 6, 6
BOTTOM_ABOVE_CAPSULE = 90      # 默认位置：比自己说话的悬浮条再高这么多
_KEYS = ("speaker_view", "speaker_pin", "subtitle_background", "subtitle_show_source",
         "subtitle_lines", "subtitle_hold_s", "subtitle_font_size", "subtitle_locked")


@dataclass(frozen=True)
class Entry:
    text: str
    extra: str = ""            # 双语时的原文
    speaker: str = ""
    color: str = ""


class SubtitleStore(QObject):
    """记着每一行最后一次变化的时间，挑出这会儿该显示的几句。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.clock = clock
        self.feed = PinFeed(self)
        self.feed.history_limit = 20
        self._seen: dict[int, float] = {}
        self.feed.rowsInserted.connect(lambda _p, first, last: self._touch(first, last))
        self.feed.dataChanged.connect(lambda top, bottom, *_a: self._touch(top.row(), bottom.row()))

    def _touch(self, first: int, last: int) -> None:
        now = self.clock()
        for row in self.feed.rows[first:last + 1]:
            self._seen[row.uid] = now

    def entries(self, show_source: bool, lines: int, hold_s: float) -> list[Entry]:
        """最近的 `lines` 句，旧的在前。正在说的那句不过期。"""
        now = self.clock()
        out: list[Entry] = []
        for row in reversed(self.feed.rows):
            if len(out) >= max(1, lines):
                break
            if row.kind == "error":
                continue
            live = row.kind.startswith("live")
            age = now - self._seen.get(row.uid, now)
            if not live and age > hold_s:
                continue
            src, _src_roman, dst, _roman = row.shown()
            if dst:
                text, extra = dst, src if show_source else ""
            elif show_source or (not live and (not row.pairable or age > WAIT_SOURCE_S)):
                text, extra = src, ""
            else:
                continue                        # 只显示译文：等译文到
            if text:
                out.append(Entry(text, extra, row.speaker, row.speaker_color))
        return out[::-1]

    def clear(self) -> None:
        self.feed.clear()
        self._seen.clear()


# ---------------------------------------------------------------------------
# 画法
# ---------------------------------------------------------------------------
def _font(pixels: int) -> QFont:
    font = QFont()
    font.setPixelSize(max(10, pixels))
    font.setBold(True)
    return font


def _wrap(text: str, font: QFont, width: float) -> list[str]:
    layout = QTextLayout(text.replace("\n", " "), font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    layout.beginLayout()
    out = []
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(width)
        out.append(layout.text()[line.textStart():line.textStart() + line.textLength()].strip())
    layout.endLayout()
    return out[-MAX_WRAP:]


def _blocks(entries: list[Entry], width: int, font_px: int) -> list[tuple[list, float, float]]:
    """每句一块：([(文字, 字体, 颜色)], 宽, 高)。"""
    big, small = _font(font_px), _font(round(font_px * 0.68))
    room = max(80.0, width - 2 * PAD_X - 8)
    blocks = []
    for entry in entries:
        rows = []
        if entry.speaker:
            rows.append((entry.speaker, small, entry.color or "#9fd0ff"))
        if entry.extra:
            rows += [(t, small, "#d0d0d0") for t in _wrap(entry.extra, small, room)]
        rows += [(t, big, "#ffffff") for t in _wrap(entry.text, big, room)]
        wide = max((QFontMetricsF(f).horizontalAdvance(t) for t, f, _c in rows), default=0.0)
        tall = sum(QFontMetricsF(f).height() for _t, f, _c in rows)
        blocks.append((rows, wide + 2 * PAD_X, tall + 2 * PAD_Y))
    return blocks


def height_for(entries: list[Entry], width: int, font_px: int) -> int:
    blocks = _blocks(entries, width, font_px)
    return int(sum(h for _r, _w, h in blocks) + GAP * max(0, len(blocks) - 1) + 0.999)


def paint(painter: QPainter, entries: list[Entry], width: int, bottom: float, font_px: int,
          background: str) -> None:
    """水平居中、贴着 `bottom` 往上画。`background`：box 半透明黑底 / clear 只描边。"""
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    y = bottom
    for rows, wide, tall in reversed(_blocks(entries, width, font_px)):
        y -= tall
        if background == "box":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 170))
            painter.drawRoundedRect(QRectF((width - wide) / 2, y, wide, tall), 10, 10)
        line_y = y + PAD_Y
        for text, font, color in rows:
            metrics = QFontMetricsF(font)
            path = QPainterPath()
            path.addText(QPointF((width - metrics.horizontalAdvance(text)) / 2,
                                 line_y + metrics.ascent()), font, text)
            if background != "box":
                pen = QPen(QColor(0, 0, 0, 230), max(3.0, font.pixelSize() * 0.18))
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.strokePath(path, pen)
            painter.fillPath(path, QColor(color))
            line_y += metrics.height()
        y -= GAP


# ---------------------------------------------------------------------------
# 桌面窗口
# ---------------------------------------------------------------------------
class SubtitleWindow(QWidget):
    """锁定时鼠标穿透；解锁时能拖，带虚线框和示例字。位置记的是底边中点。"""

    def __init__(self, anchor: QPoint, locked: bool,
                 on_move: Callable[[QPoint], None] | None = None) -> None:
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
                 | Qt.WindowType.NoDropShadowWindowHint)
        if locked:
            flags |= Qt.WindowType.WindowTransparentForInput
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.anchor = QPoint(anchor)
        self.locked = locked
        self.on_move = on_move
        self.entries: list[Entry] = []
        self.font_px = 26
        self.style_name = "box"
        self._grab: QPoint | None = None
        if not locked:
            self.setCursor(Qt.CursorShape.SizeAllCursor)

    def render_entries(self, entries: list[Entry], font_px: int, background: str) -> None:
        self.entries, self.font_px, self.style_name = entries, font_px, background
        screen = QGuiApplication.screenAt(self.anchor) or QGuiApplication.primaryScreen()
        width = min(1100, int(screen.availableGeometry().width() * 0.7))
        height = max(40, height_for(entries, width, font_px) + 8)
        self.setGeometry(self.anchor.x() - width // 2, self.anchor.y() - height, width, height)
        self.show()
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        if not self.locked:
            painter.setPen(QPen(QColor(255, 255, 255, 200), 1, Qt.PenStyle.DashLine))
            painter.setBrush(QColor(0, 0, 0, 40))
            painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        paint(painter, self.entries, self.width(), self.height() - 4, self.font_px,
              self.style_name)
        painter.end()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._grab = event.globalPosition().toPoint() - self.anchor

    def mouseMoveEvent(self, event) -> None:
        if self._grab is not None:
            target = event.globalPosition().toPoint() - self._grab
            self.move(self.pos() + target - self.anchor)
            self.anchor = target

    def mouseReleaseEvent(self, _event) -> None:
        if self._grab is not None:
            self._grab = None
            if self.on_move is not None:
                self.on_move(self.anchor)


class SubtitleController(QObject):
    """样式选了「屏幕字幕」时接手扬声器通道的显示。"""

    def __init__(self, ctx: AppContext, parent: QObject | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.store = SubtitleStore(clock, self)
        self.window: SubtitleWindow | None = None
        self._registered = False
        self._drawn: tuple = ()
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self.refresh)
        ctx.bridge.engine_event.connect(self._on_event)
        ctx.settings_changed.connect(self._on_setting)
        ctx.saved.connect(self.sync)
        if ctx.speaker is not None:
            ctx.speaker.pin_requested.connect(self.sync)
            ctx.speaker.listening_changed.connect(self._on_listening)
        self.sync()

    @property
    def active(self) -> bool:
        s = self.ctx.settings
        return s.speaker_view == "subtitle" and bool(s.speaker_pin)

    @property
    def listening(self) -> bool:
        speaker = self.ctx.speaker
        return bool(speaker is not None and speaker.active())

    def default_anchor(self) -> QPoint:
        area = QGuiApplication.primaryScreen().availableGeometry()
        return QPoint(area.center().x(),
                      area.bottom() - int(self.ctx.settings.overlay_gap) - BOTTOM_ABOVE_CAPSULE)

    def anchor(self) -> QPoint:
        s = self.ctx.settings
        if s.subtitle_placed:
            point = QPoint(int(s.subtitle_x), int(s.subtitle_y))
            if QGuiApplication.screenAt(point - QPoint(0, 10)) is not None:   # 副屏拔了就回默认
                return point
        return self.default_anchor()

    def _register(self, on: bool) -> None:
        engine = self.ctx.engine
        if engine is None or on == self._registered:
            return
        if on:
            engine.router.register("speaker", self._on_text)
        else:
            engine.router.unregister("speaker", self._on_text)
        self._registered = on

    def _on_text(self, text: str, meta: dict | None = None) -> None:
        """发布线程里调：只投事件。"""
        info = dict(meta or {})
        info.setdefault("ts", time.time())
        self.ctx.bridge.post(APPEND_EVENT, {"text": text, "meta": info})

    def _on_event(self, name: str, payload: object) -> None:
        if not self.active:
            return
        from .pins import feed_pin

        if feed_pin(self.store.feed, name, payload, APPEND_EVENT):
            self.refresh()

    def _on_listening(self, on: bool) -> None:
        if not on:
            self.store.feed.drop_caption()
        self.sync()

    def _on_setting(self, key: str) -> None:
        if key in _KEYS:
            self.sync()

    def sync(self) -> None:
        self._register(self.active)
        if not self.active:
            self._timer.stop()
            self.store.clear()
            self._drop()
            return
        self._timer.start()
        self._drawn = ()
        self.refresh()

    def refresh(self) -> None:
        if not self.active:
            return
        s = self.ctx.settings
        locked = bool(s.subtitle_locked)
        entries: list[Entry] = []
        if self.listening:
            entries = self.store.entries(s.subtitle_show_source, s.subtitle_lines,
                                         s.subtitle_hold_s)
        if not entries and not locked:
            entries = [Entry(tr("字幕显示在这里，拖到想要的位置后回到软件里锁定"))]
        if not entries:
            self._drawn = ()
            if self.window is not None:
                self.window.hide()
            return
        if self.window is not None and self.window.locked != locked:
            self._drop()
        if self.window is None:
            self.window = SubtitleWindow(self.anchor(), locked, self._moved)
        state = (tuple(entries), s.subtitle_font_size, s.subtitle_background,
                 self.window.anchor.x(), self.window.anchor.y())
        if state != self._drawn or not self.window.isVisible():
            self._drawn = state
            self.window.render_entries(entries, int(s.subtitle_font_size), s.subtitle_background)

    def reset_position(self) -> None:
        self.ctx.settings.subtitle_placed = False
        self.ctx.schedule_save()
        self._drop()
        self.refresh()

    def _moved(self, point: QPoint) -> None:
        s = self.ctx.settings
        s.subtitle_x, s.subtitle_y, s.subtitle_placed = point.x(), point.y(), True
        self.ctx.schedule_save()

    def _drop(self) -> None:
        window, self.window = self.window, None
        self._drawn = ()
        if window is not None:
            window.hide()
            window.deleteLater()

    def close(self) -> None:
        self._timer.stop()
        self._register(False)
        self._drop()
