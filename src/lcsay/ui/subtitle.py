"""扬声器通道的「屏幕字幕」样式：像游戏里 NPC 说话，译文直接浮在画面中间偏下。

和聊天窗口是同一路数据（`feed_pin` 写进 `PinFeed`），只换画法（`subtitle_paint.py`）。
桌面是一扇透明小窗：没锁定时鼠标放上去浮出工具条、能拖，锁定后点不到。
VR 里把同样的画面传给 SteamVR（见 `vr/speaker.py`）。

停留时间从**译文出来**开始算，字多的多停一会儿；前面的句子没消失，后面的不会先消失。
句数满了就顶掉最老的一句。
"""

from __future__ import annotations

import logging
import math
import time
import unicodedata
from collections.abc import Callable

from PySide6.QtCore import QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen, QRegion
from PySide6.QtWidgets import QFrame, QHBoxLayout, QToolButton, QWidget

from ..i18n import tr
from ..pin_model import Row, stamp
from ..spatial import SAME_SPOT, screen_place
from ..spatial import arrow as spatial_arrow
from . import icons
from .context import AppContext
from .pin_window import PinFeed
from .screens import ScreenKeeper
from .speaker_names import lang_tag, person_color, person_name
from .subtitle_dodge import Dodge
from .subtitle_motion import SubtitleMotion
from .subtitle_paint import BlockCache, Entry, SubtitleStyle
from .subtitle_panel import SubtitlePanel

log = logging.getLogger("ui.subtitle")

APPEND_EVENT = "subtitle_append"
#: 译文这么久还没到，先把原文顶上去，别让屏幕空着
WAIT_SOURCE_S = 4.0
#: 等译文最多等这么久，之后当它不会来了，开始计时
WAIT_MAX_S = 20.0
#: 超过这么多个「字宽」之后，每多一个多停这么多秒
FREE_UNITS, EXTRA_PER_UNIT = 12.0, 0.15
#: 「再看一眼」叫回最近几句，至少停多久；字多的多停（每字宽 `EXTRA_PER_UNIT` 秒），最多停多久
RECALL_LINES, RECALL_S, RECALL_MAX_S = 5, 6.0, 20.0
#: 没开实时字幕时方位紧跟在字后面到：最多等它这么久，免得字幕先亮在中间再滑到旁边。
#: 比定时刷新（TICK_MS）长一点，等不到时下一次刷新就显示
SPOT_WAIT_S = 0.3
#: 刚开始听、还没人说话时，先亮一会儿让人知道字幕在哪
PLACEHOLDER_S = 8.0
TICK_MS = 200
BOTTOM_ABOVE_CAPSULE = 90      # 默认位置：比自己说话的悬浮条再高这么多
TOOLBAR_H = 42                 # 工具条 ~32 高，再留出块外圈的描边（4）和一点缝
TOOLBAR_HIDE_MS = 700
ANIM_MS = 16                   # 字幕滑动动画的帧间隔
EDGE = 8                       # 重画时比字幕块多擦一圈：描边和抗锯齿会出去一点
JUMP_LOG_PX = 40               # 某块一帧里移动超过这么多像素就记一行日志（只记数字）
JUMP_LOG_EVERY_S = 2.0         # 日志最多这么久记一行，免得刷屏
_KEYS = ("speaker_view", "speaker_pin", "speaker_preview", "speaker_show_name",
         "speaker_show_lang", "spatial_mark")


def _units(text: str) -> float:
    """字宽：全角字算 1，半角算半个。"""
    return sum(1.0 if unicodedata.east_asian_width(c) in "WF" else 0.5 for c in text)


def hold_for(text: str, base: float) -> float:
    """这一句停几秒：基础时长，长句按字数加（最多加到三倍）。"""
    return base + min(base * 2, max(0.0, _units(text) - FREE_UNITS) * EXTRA_PER_UNIT)


class SubtitleStore(QObject):
    """记着每一句什么时候翻好的，挑出这会儿该显示的几句。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.clock = clock
        self.feed = PinFeed(self)
        self.feed.history_limit = 40
        self._seen: dict[int, float] = {}       # 最后一次变化
        self._said: dict[int, float] = {}       # 这句说完（原文定稿）的时刻
        self._done: dict[int, float] = {}       # 译文定下来的时刻
        self._gone: set[int] = set()            # 已经消失的，不再回来
        self._sources: set[int] = set()         # 原文行（不算没配上对、单独成行的译文）
        self._born: dict[int, float] = {}       # 这一行刚出来的时刻
        #: 按声音方位摆的：每一句定在哪个声像（None = 没量到，摆在原位）。定了就不再改
        self._spots: dict[int, float | None] = {}
        self._back: dict[int, bool] = {}        # 叫回来再看的：叫的时候是不是已经消失了
        self._back_until = 0.0
        self.feed.rowsInserted.connect(lambda _p, first, last: self._touch(first, last))
        self.feed.dataChanged.connect(lambda top, bottom, *_a: self._touch(top.row(), bottom.row()))

    def _touch(self, first: int, last: int) -> None:
        now = self.clock()
        for row in self.feed.rows[first:last + 1]:
            self._seen[row.uid] = now
            self._born.setdefault(row.uid, now)
            if row.pairable:
                self._sources.add(row.uid)
            if not row.kind.startswith("live"):
                self._said.setdefault(row.uid, now)
            self._settle(row, now)

    def _settle(self, row: Row, now: float) -> None:
        if not row.kind.startswith("live") and not row.pairable:
            self._done.setdefault(row.uid, now)

    def _ready_at(self, row: Row, now: float) -> float | None:
        """这一句从什么时候开始计时；还在说或还在等译文是 None。"""
        if row.kind.startswith("live"):
            return None
        self._settle(row, now)
        done = self._done.get(row.uid)
        if done is not None:
            return done
        waited = self._seen.get(row.uid, now) + WAIT_MAX_S
        return waited if now >= waited else None

    def _spot(self, row: Row) -> float | None:
        """这一句摆在哪个声像：第一次显示时定下来，之后说话的人走动、转头都不跟着挪。

        和前面某一句方向差不多就用那一句的位置（从最近的找起），两个人轮着说各回各的位置。
        比的是当时定下的位置，不是上一句实际量到的，慢慢走远了照样会换。
        """
        if row.uid not in self._spots:
            pan = row.pan
            if pan is not None:
                pan = next((old for old in reversed(self._spots.values())
                            if old is not None and abs(old - pan) < SAME_SPOT), pan)
            self._spots[row.uid] = pan
        return self._spots[row.uid]

    @property
    def recalling(self) -> bool:
        if self._back and self.clock() >= self._back_until:
            self._back.clear()
        return bool(self._back)

    def recall(self) -> bool:
        """把最近几句叫回来再看一会儿；正看着时再叫一次就收起。没有可看的返回 False。"""
        if self.recalling:
            self._back.clear()
            return True
        rows = [row for row in self.feed.rows if row.kind != "error"][-RECALL_LINES:]
        self._back = {row.uid: row.uid in self._gone for row in rows}
        units = sum(_units(dst or src) for src, _r, dst, _d in (row.shown() for row in rows))
        self._back_until = self.clock() + min(RECALL_MAX_S, RECALL_S + units * EXTRA_PER_UNIT)
        return bool(rows)

    def entries(self, show_source: bool, lines: int, hold_s: float,
                show_time: bool = False, show_name: bool = True,
                show_lang: bool = False, show_translation: bool = True,
                show_spatial: bool = False, by_place: bool = False,
                notes_only: bool = False) -> list[Entry]:
        """现在该显示的句子，旧的在前，最多 `lines` 句。

        不显示译文时原文就是正文，也不等译文：说完就开始计时。
        原文译文都显示时，大字只留给译文：还没到就先占着那一行（`Entry.waiting`），
        没翻出来就只有小字原文。边听边翻时，半句译文后面一直挂着点，整句的到了才去掉。
        声音方位二选一：`by_place` 把字幕摆到那个方向（见 `_spot`），`show_spatial` 在字幕前面
        画箭头（箭头一样宽，换了也不挪字，所以一直跟着声音）。
        叫回来再看的（`recall`）不管过没过期都给，已经消失过的带上时间，和新说的分得开。
        """
        if self.recalling:
            lines = max(lines, RECALL_LINES)
        now = self.clock()
        out: list[Entry] = []
        floor = 0.0                             # 前面的句子最早什么时候走
        for row in self.feed.rows:
            back = row.uid in self._back
            if row.kind == "error" or (not back and (
                    row.uid in self._gone or (notes_only and not row.note))):
                continue
            src, _src_roman, dst, _roman = row.shown()
            if not show_translation:
                src, dst = src or dst, ""       # 只有译文、没有原文的行照样显示
            ready = (self._ready_at(row, now) if show_translation
                     else None if row.kind.startswith("live")
                     else self._said.setdefault(row.uid, now))
            floor = max(floor, math.inf if ready is None
                        else ready + hold_for(dst or src, hold_s))
            if now >= floor:
                self._gone.add(row.uid)
                if not back:
                    continue
            live = row.kind.startswith("live")
            waiting = False
            guess = ""                          # 实时字幕里还在猜的那段：淡色接在确定部分后面
            if live:
                src, guess = ("", src) if row.kind == "live-dim" else (src, row.guess)
            if not show_translation:
                text, extra, where = src, "", "text"
            elif dst:
                text, extra, where = dst, src if show_source else "", "extra"
                guess = guess if show_source else ""
                waiting = row.draft and ready is None
            elif show_source or (not live and (
                    not row.pairable or now - self._seen.get(row.uid, now) > WAIT_SOURCE_S)):
                if show_source and row.uid in self._sources:
                    # 还没有译文：原文照「原文」的样子画（小、淡色），大字那一行先占着。
                    # 原文画成大字会被当成译文；不占着，译文一来又从一行突然跳成两行
                    text, extra, where, waiting = "", src, "extra", ready is None
                else:
                    text, extra, where = src, "", "text"
            else:
                continue                        # 只显示译文：等译文到
            if by_place and not row.mine and row.pan is None and row.uid not in self._spots \
                    and now - self._born.get(row.uid, now) < SPOT_WAIT_S:
                continue                        # 方位马上就到，到了直接出现在那边
            if text or extra or guess:
                name = row.speaker if show_name or row.mine else ""
                if row.crowd:                   # 不止一个人：只说「多人」，不挂某一个人的名字
                    name = tr("多人")
                if show_lang and not row.note:  # 说话人前面标这句是什么语言
                    name = " ".join(x for x in (lang_tag(row.src or text), name) if x)
                mark = (spatial_arrow(row.pan, row.dist)
                        if show_spatial and row.pan is not None and not row.mine else "")
                spot = self._spot(row) if by_place and not row.mine else None
                place = None if spot is None else screen_place(spot)
                out.append(Entry(text, extra, name, "" if row.crowd else row.speaker_color,
                                 stamp(row.ts) if show_time or self._back.get(row.uid) else "",
                                 guess,
                                 where if guess else "", row.uid,
                                 live or (row.draft and show_translation), waiting,
                                 spatial=mark, place=place))
        return out[-max(1, lines):]

    def clear(self) -> None:
        self.feed.clear()
        self._seen.clear()
        self._said.clear()
        self._done.clear()
        self._gone.clear()
        self._sources.clear()
        self._born.clear()
        self._spots.clear()
        self._back.clear()


def preview_entries(count: int, show_source: bool, show_time: bool, now: float = 0.0,
                    show_name: bool = True, show_lang: bool = False,
                    show_translation: bool = True) -> list[Entry]:
    """调样式用的示例句子，长短不一、两个说话人轮着来。"""
    samples = (
        ("Can you hear me?", tr("你听得到我吗？")),
        ("It's my first time on this map, could you show me around?",
         tr("这张地图我是第一次来，能带我逛一圈吗？")),
        ("ちょっと待って、アバターを替えてくる。", tr("等一下，我去换个模型。")),
        ("Let's meet at the entrance in about five minutes then.",
         tr("那我们大概五分钟后在门口集合吧。")),
    )
    now = now or time.time()
    count = max(1, count)
    out = []
    for index in range(count):
        src, dst = samples[index % len(samples)]
        number = index % 2 + 1
        at = stamp(now - (count - 1 - index) * 7) if show_time else ""
        label = " ".join(x for x in (lang_tag(src) if show_lang else "",
                                     person_name("", number) if show_name else "") if x)
        text, extra = (dst, src if show_source else "") if show_translation else (src, "")
        out.append(Entry(text, extra, label, person_color(number), at))
    return out


# ---------------------------------------------------------------------------
# 桌面窗口
# ---------------------------------------------------------------------------
class SubtitleWindow(QWidget):
    """锁定时鼠标穿透；没锁定时能拖，鼠标放上去浮出工具条。位置记的是底边中点。

    `spread`：字幕按声音方位左右挪，窗口铺满整个屏幕宽；折行宽度仍按设置来。
    """

    def __init__(self, anchor: QPoint, locked: bool,
                 on_move: Callable[[QPoint], None] | None = None,
                 on_action: Callable[[str], None] | None = None) -> None:
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
                 | Qt.WindowType.NoDropShadowWindowHint)
        if locked:
            flags |= Qt.WindowType.WindowTransparentForInput
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        self.anchor = QPoint(anchor)
        self.locked = locked
        ScreenKeeper(self, self._fit)
        self.on_move = on_move
        self.on_action = on_action
        self.entries: list[Entry] = []
        self.style_data = SubtitleStyle()
        self.width_percent = 70
        self.spread = False
        self.hovered = False
        self._grab: QPoint | None = None
        #: 每一块现在画在哪（左边、离窗口底边的距离，键是句子的 uid）。目标位置一变，
        #: 它按时间常数滑过去，而不是一帧跳过去：最上面一句走了、实时句折行数变了都不再抖
        self.motion = SubtitleMotion()
        self._cache = BlockCache()
        self._seen_top: dict[int, float] = {}       # 上一帧每块在屏幕上的位置（排查跳动用）
        self._seen_geometry = QRect()
        self._seen_at = 0.0
        self._jump_logged = 0.0
        self._last = time.monotonic()
        self._anim = QTimer(self)
        self._anim.setTimerType(Qt.TimerType.PreciseTimer)
        self._anim.setInterval(ANIM_MS)
        self._anim.timeout.connect(self._step)
        # 上一次画时每块在哪、多不透明，只重画变了的地方
        self._drawn_at: dict[int, tuple[QRectF, float]] = {}
        self._want = 0
        self._content = 0
        self._leave = QTimer(self)
        self._leave.setSingleShot(True)
        self._leave.setInterval(TOOLBAR_HIDE_MS)
        self._leave.timeout.connect(self._unhover)
        self.toolbar: QFrame | None = None
        self.dodge = Dodge(self)
        if not locked:
            self.setCursor(Qt.CursorShape.SizeAllCursor)
            self._build_toolbar()

    def _build_toolbar(self) -> None:
        bar = QFrame(self)
        bar.setObjectName("SubtitleBar")
        bar.setCursor(Qt.CursorShape.ArrowCursor)
        bar.setStyleSheet(
            "#SubtitleBar { background: rgba(20, 24, 30, 235); border-radius: 8px; }"
            "QToolButton { border: 0; border-radius: 6px; background: transparent; }"
            "QToolButton:hover { background: rgba(255, 255, 255, 45); }")
        row = QHBoxLayout(bar)
        row.setContentsMargins(4, 3, 4, 3)
        row.setSpacing(2)
        for name, icon, tip in (("settings", "gear", "字幕样式设置"),
                                ("mine", "mic", "把我说的话也显示进来"),
                                ("follow", "follow", "字幕出现在说话的人那一边"),
                                ("lock", "lock", "锁定（之后鼠标点不到字幕）"),
                                ("close", "close", "关闭字幕并停止扬声器识别")):
            button = QToolButton(bar)
            button.setObjectName(name)
            button.setIcon(icons.icon(icon, "#ffffff", 16))
            button.setIconSize(QSize(16, 16))
            button.setFixedSize(28, 26)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(tr(tip))
            button.setAccessibleName(tr(tip))
            button.clicked.connect(lambda _c=False, n=name: self._act(n))
            row.addWidget(button)
        bar.adjustSize()
        bar.hide()
        self.toolbar = bar

    def light(self, name: str, icon: str, on: bool) -> None:
        """工具条上的开关：开着时图标是亮蓝色。"""
        button = self.toolbar.findChild(QToolButton, name) if self.toolbar else None
        if button is not None:
            button.setIcon(icons.icon(icon, "#4cc2ff" if on else "#ffffff", 16))

    def _act(self, name: str) -> None:
        if self.on_action is not None:
            self.on_action(name)

    def render_entries(self, entries: list[Entry], style: SubtitleStyle,
                       width_percent: int, spread: bool = False) -> None:
        self.spread = spread
        self.entries, self.style_data = list(entries), style
        self.width_percent = width_percent
        screen = QGuiApplication.screenAt(self.anchor) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        width = self._column()
        top = 0 if self.locked else TOOLBAR_H
        room = int(area.height() * 0.85) - top
        self.motion.floor_live(self.entries, width, style)
        content = self._content_height(width, style)
        while len(self.entries) > 1 and content > room:      # 屏幕装不下：先丢旧的
            self.entries.pop(0)
            content = self._content_height(width, style)
        self._content = content
        # 窗口高度固定成屏幕能给的最大值，字幕多了少了都不改窗口尺寸：
        # 改尺寸时系统会先拿旧画面补一帧，下一条字幕一出现整块就上下跳一下。
        # 窗口是透明的，空的地方看不见也点不到
        self._want = room + top
        if self._frame() != self.geometry() or not self.isVisible():
            self._fit()
        self._retarget()
        self.show()

    def vanish(self) -> None:
        """收起来之前先擦干净：系统留着窗口最后一帧，再显示时会先亮一下旧的几行。"""
        if self.isVisible():
            self.entries = []
            self._content = 0
            self._anim.stop()
            self.motion.retarget([], self.width(), float(self.height() - 4), self.style_data)
            self.repaint()
        self.dodge.set_active(False)
        self.hide()

    def _content_height(self, width: int, style: SubtitleStyle) -> int:
        return self.motion.content_height(self.entries, width, style)

    def _fit(self) -> None:
        """把窗口摆好：宽度跟着设置，高度是固定的，底边（锚点）不动。"""
        geometry = self._frame()
        resized = geometry != self.geometry()
        if resized:
            self.setGeometry(geometry)
        self._place_toolbar(self._content)
        self._retarget()
        if resized and self.isVisible():
            self.repaint()          # 马上按新尺寸画，不然系统会拿旧画面多顶一帧，字幕就跳一下

    def _screen_area(self) -> QRect:
        screen = QGuiApplication.screenAt(self.anchor) or QGuiApplication.primaryScreen()
        return screen.availableGeometry()

    def _column(self) -> int:
        """一句字幕最宽多少（折行按它算）。"""
        return max(280, int(self._screen_area().width() * self.width_percent / 100))

    def _frame(self) -> QRect:
        width, area = self._column(), self._screen_area()
        left = area.left() if self.spread else self.anchor.x() - width // 2
        return QRect(left, self.anchor.y() - self._want,
                     area.width() if self.spread else width, self._want)

    def _shift(self) -> int:
        """排版坐标（0 = 字幕那一栏的左边）换成窗口坐标要加多少。"""
        if not self.spread:
            return 0
        return self.anchor.x() - self._column() // 2 - self._frame().left()

    def _retarget(self) -> None:
        """算出每一块该在哪，并让动画往那儿走。"""
        shift = self._shift()
        self.motion.retarget(self.entries, self._column(), float(self.height() - 4),
                             self.style_data, (-shift, self.width() - shift))
        if self.motion.moving():
            self._last = time.monotonic()
            if not self._anim.isActive():
                self._anim.start()
        self._place_toolbar(self._content)
        self._touch(everything=True)

    def _touch(self, everything: bool = False) -> None:
        """只重画字幕占的地方：窗口铺满屏幕宽，整窗重画多半是在擦透明的空地。
        `everything`：字也可能变了，每块都画；否则只画挪了位置的。"""
        now = {id(block): (rect, alpha) for block, rect, alpha in self._drawn_blocks()}
        dirty = QRegion()
        for key in now.keys() | self._drawn_at.keys():
            old, new = self._drawn_at.get(key), now.get(key)
            if everything or old != new:
                for spot in (old, new):
                    if spot is not None:
                        dirty += spot[0].toAlignedRect().adjusted(-EDGE, -EDGE, EDGE, EDGE)
        self._drawn_at = now
        if not dirty.isEmpty():
            self.update(dirty)

    def _step(self) -> None:
        now = time.monotonic()
        dt, self._last = now - self._last, now
        if not self.motion.step(dt):
            self._anim.stop()
        self._place_toolbar(self._content)
        self._touch()

    def shown_rects(self) -> list[QRectF]:
        """现在每一块画在哪（窗口坐标）。"""
        return [rect for _block, rect in self._shown()]

    def _shown(self) -> list:
        shift = self._shift()
        return [(block, rect.translated(shift, 0)) for block, rect in self.motion.shown()]

    def _drawn_blocks(self) -> list:
        shift = self._shift()
        return [(block, rect.translated(shift, 0), alpha)
                for block, rect, alpha in self.motion.drawn()]

    def _place_toolbar(self, content: int) -> None:
        bar = self.toolbar
        if bar is None:
            return
        x = 8 if self.style_data.align == "left" else (self.width() - bar.width()) // 2
        # 以最上面一块字幕现在实际画的位置为准：算出来的内容高度和滑动中的位置、
        # 块外圈的留白不总是一致，按它摆会压到最上面那句
        rects = self.shown_rects()
        if self.spread and rects:           # 跟着最上面那一块走
            x = int(max(0, min(self.width() - bar.width(),
                               rects[0].center().x() - bar.width() / 2)))
        edge = min((rect.top() for rect in rects), default=self.height() - 4 - content)
        bar.move(x, max(0, int(edge) - bar.height() - 6))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rects = self.shown_rects()
        ratio = self.devicePixelRatioF()
        shown = self._shown()
        for block, rect, alpha in self._drawn_blocks():
            self._cache.draw(painter, block, rect, self.style_data, ratio, alpha)
        self._cache.end_frame()
        self._watch_jumps(shown)
        if not self.locked:
            # 全透明的像素点不到：字幕占的地方铺一层看不见的底，才能悬浮和拖动
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOver)
            for rect in rects:
                painter.fillRect(rect, QColor(0, 0, 0, 1))
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            if self.hovered:
                painter.setPen(QPen(QColor(255, 255, 255, 170), 1, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                for rect in rects:
                    painter.drawRoundedRect(QRectF(rect), self.style_data.radius,
                                            self.style_data.radius)
        painter.end()

    def _watch_jumps(self, shown: list) -> None:
        """某一块一帧里在屏幕上移了很远，记一行（窗口怎么变的、隔了多久），方便事后查跳动。

        只记数字：字幕内容是用户说的话，不进日志。
        """
        now = time.monotonic()
        tops = {block.key: self.y() + rect.top() for block, rect in shown if block.key}
        if self._seen_at:
            for key, top in tops.items():
                before = self._seen_top.get(key)
                if (before is not None and abs(top - before) > JUMP_LOG_PX
                        and now - self._jump_logged > JUMP_LOG_EVERY_S):
                    self._jump_logged = now
                    old, new = self._seen_geometry, self.geometry()
                    log.info("字幕跳动：一帧内移了 %+.0f px，窗口 %dx%d@%d → %dx%d@%d，"
                             "距上一帧 %.0f ms，动画%s，共 %d 块",
                             top - before, old.width(), old.height(), old.y(),
                             new.width(), new.height(), new.y(), (now - self._seen_at) * 1000,
                             "在走" if self._anim.isActive() else "没在走", len(tops))
        self._seen_top, self._seen_geometry, self._seen_at = tops, self.geometry(), now

    # ---------- 鼠标 ----------
    def enterEvent(self, event) -> None:
        self._leave.stop()
        if self.toolbar is not None:
            self.hovered = True
            self._place_toolbar(self._content)
            self.toolbar.show()
            self.toolbar.raise_()
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self.hovered:
            self._leave.start()
        super().leaveEvent(event)

    def _unhover(self) -> None:
        if self._grab is not None:
            self._leave.start()
            return
        self.hovered = False
        if self.toolbar is not None:
            self.toolbar.hide()
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._grab = event.globalPosition().toPoint() - self.anchor

    def mouseMoveEvent(self, event) -> None:
        if self._grab is not None:
            target = event.globalPosition().toPoint() - self._grab
            if self.spread:                 # 左右由声音定，只能上下拖
                target.setX(self.anchor.x())
            self.move(self.pos() + target - self.anchor)
            self.anchor = target

    def mouseReleaseEvent(self, _event) -> None:
        if self._grab is not None:
            self._grab = None
            if self.on_move is not None:
                self.on_move(self.anchor)


class SubtitleController(QObject):
    """样式选了「屏幕字幕」时接手扬声器通道的显示。"""

    settings_requested = Signal()

    def __init__(self, ctx: AppContext, parent: QObject | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.clock = clock
        self.store = SubtitleStore(clock, self)
        self.window: SubtitleWindow | None = None
        self.panel: SubtitlePanel | None = None  # 调样式面板，预览时才有
        #: 主窗口（装好后由外面给）：它投在 VR 里时面板要做在它里面
        self.main_window: QWidget | None = None
        self._registered = False
        self._drawn: tuple = ()
        self._since = clock()                   # 这一轮从什么时候开始听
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
    def wanted(self) -> bool:
        """平时（不算预览）要不要显示扬声器通道的字幕。"""
        s = self.ctx.settings
        return s.speaker_view == "subtitle" and bool(s.speaker_pin)

    @property
    def active(self) -> bool:
        return self.wanted or (self.ctx.speaker_preview
                               and self.ctx.settings.speaker_view == "subtitle")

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
        if not self.wanted:
            return
        from .pins import feed_pin  # pins 要用这里的示例句子，反过来只能现取

        if feed_pin(self.store.feed, name, payload, APPEND_EVENT,
                    mine=self.ctx.settings.speaker_show_mic):
            self.refresh()

    def recall(self) -> bool:
        """「再看一眼刚才的字幕」：没在听的时候也能叫。"""
        if not self.wanted or not self.store.recall():
            return False
        self.refresh()
        return True

    def _on_listening(self, on: bool) -> None:
        if on:
            self._since = self.clock()
        else:
            self.store.feed.drop_caption()
        self.sync()

    def _on_setting(self, key: str) -> None:
        if key in ("speaker_preview", "speaker_view"):
            self._sync_panel()
        if key == "speaker_view" and self.ctx.hotkeys is not None:
            self.ctx.hotkeys.sync_optional("recall_hotkey")     # 聊天窗口能往上翻，用不着
        if key in _KEYS or key.startswith("subtitle_"):
            self.sync()

    def _sync_panel(self) -> None:
        wanted = self.ctx.speaker_preview and self.ctx.settings.speaker_view == "subtitle"
        if not wanted:
            panel, self.panel = self.panel, None
            if panel is not None:
                panel.hide()
                panel.deleteLater()
            return
        if self.panel is None:
            main = self.main_window
            host = main if main is not None and main.property("mirrored") else None
            self.panel = SubtitlePanel(self.ctx, host)
            self.panel.open()

    def sync(self) -> None:
        self._register(self.wanted)
        if not self.wanted:
            self.store.clear()
        if not self.active:
            self._timer.stop()
            self._drop()
            return
        self._timer.start()
        self._drawn = ()
        self.refresh()

    def _entries(self) -> list[Entry]:
        s = self.ctx.settings
        if self.ctx.speaker_preview:
            return preview_entries(s.subtitle_lines, s.subtitle_show_source, s.subtitle_show_time,
                                   self.ctx.preview_since, s.speaker_show_name,
                                   s.speaker_show_lang, s.subtitle_show_translation)
        listening = self.listening              # 没在听时只显示插件的提示
        entries = self.store.entries(s.subtitle_show_source, s.subtitle_lines,
                                     s.subtitle_hold_s, s.subtitle_show_time, s.speaker_show_name,
                                     s.speaker_show_lang, s.subtitle_show_translation,
                                     by_place=bool(s.spatial_mark), notes_only=not listening)
        if listening and not entries and self.clock() - self._since < PLACEHOLDER_S:
            return [Entry(tr("扬声器字幕显示在这里，等对方说话…"))]
        return entries

    def refresh(self) -> None:
        if not self.active:
            return
        s = self.ctx.settings
        locked = bool(s.subtitle_locked)
        entries = self._entries()
        if not entries:
            if self.window is not None and self.window.hovered:
                return                          # 鼠标正放在上面，别从手底下消失
            self._drawn = ()
            if self.window is not None:
                self.window.vanish()
            return
        if self.window is not None and self.window.locked != locked:
            self._drop()
        if self.window is None:
            self.window = SubtitleWindow(self.anchor(), locked, self._moved, self._action)
        self.window.light("mine", "mic", s.speaker_show_mic)
        self.window.light("follow", "follow", s.spatial_mark)
        style = SubtitleStyle.from_settings(s)
        spread = bool(s.spatial_mark) and not self.ctx.speaker_preview
        state = (tuple(entries), style, s.subtitle_width, spread,
                 self.window.anchor.x(), self.window.anchor.y())
        if state != self._drawn or not self.window.isVisible():
            self._drawn = state
            self.window.render_entries(entries, style, int(s.subtitle_width), spread)
        self.window.dodge.set_active(locked and bool(s.subtitle_dodge)
                                     and not self.ctx.speaker_preview)

    def _action(self, name: str) -> None:
        """工具条上的按钮。放到下一拍做：锁定和关闭都会把窗口连同按钮一起销毁。"""
        QTimer.singleShot(0, lambda: self._do(name))

    def _do(self, name: str) -> None:
        if name == "settings":
            self.settings_requested.emit()
        elif name == "mine":
            s = self.ctx.settings
            s.speaker_show_mic = not s.speaker_show_mic
            self.ctx.schedule_save()
            self.ctx.settings_changed.emit("speaker_show_mic")
            self.refresh()
        elif name == "follow":
            s = self.ctx.settings
            s.spatial_mark = not s.spatial_mark
            self.ctx.schedule_save()
            self.ctx.settings_changed.emit("spatial_mark")
            self.ctx.flash(tr("字幕会出现在说话的人那一边") if s.spatial_mark
                           else tr("字幕固定在原位，不跟着声音移动"))
        elif name == "lock":
            self.ctx.settings.subtitle_locked = True
            self.ctx.schedule_save()
            self.ctx.settings_changed.emit("subtitle_locked")
            self.ctx.flash(tr("字幕已锁定；要再拖动，到扬声器通道页关掉「锁定位置」"))
        elif name == "close" and self.ctx.speaker is not None:
            self.ctx.speaker.close_window()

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
        panel, self.panel = self.panel, None
        if panel is not None:
            panel.hide()
            panel.deleteLater()
