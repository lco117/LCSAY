"""手柄手势：手放进判定区 + 按键。纯判定，喂位置和按键状态，吐事件。

判定区、手势、按键都来自 `shortcuts`（用户在 VR 页的快捷键卡片里调）。
双手拉开 / 合拢不看位置，单独一个 `TwoHandPull`。

坐标用 OpenVR 的约定：米；+x 右、+y 上、-z 前。
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field

from .shortcuts import (
    EXIT_RATIO,
    NO_BUTTON,
    Shortcut,
    button_parts,
    local_point,
    ratio,
)

HANDS = ("left", "right")
COOLDOWN_S = 0.8
#: 同一个地方还绑着「扳机 + 抓握」时，单个键等这么久看另一个会不会跟上
CHORD_S = 0.15
#: 两个判定区中心离这么近算「同一个地方」，可以靠按键和手势区分
SAME_PLACE = 0.08

ENTER = "enter"                # 手刚进到判定区（给一下震动，让人知道按键有效了）
FIRE = "fire"                  # 触发了
START = "start"                # 「按住生效」开始
STOP = "stop"                  # 「按住生效」结束

Matrix34 = Sequence[Sequence[float]]
Vec3 = Sequence[float]


@dataclass(frozen=True)
class GestureEvent:
    kind: str
    hand: str
    action: str = ""
    shortcut: str = ""


@dataclass
class _Pending:
    """按下去了、还没决定是哪种手势。"""

    button: str
    since: float
    options: dict[str, Shortcut]           # 手势 → 条目
    released: bool = False                 # 第一下已经松开，在等第二下
    origin: tuple[float, float, float] | None = None    # 按下时手在哪（相对头），滑动用


@dataclass
class _Hand:
    inside: set[str] = field(default_factory=set)      # 上一帧在里面的条目
    since: dict[str, float] = field(default_factory=dict)   # 「停在里面」从什么时候开始
    buttons: set[str] = field(default_factory=set)     # 上一帧按着的
    pending: _Pending | None = None
    holding: Shortcut | None = None                    # 「按住生效」中
    armed: dict[str, float] = field(default_factory=dict)   # 等组合键的单键：键 → 按下时刻


def _down(buttons: Collection[str], button: str) -> bool:
    return button_parts(button) <= set(buttons)


def _keys(shortcut: Shortcut) -> set[str]:
    """这一条占着哪些键；不用按键的手势（伸入、停留、双手拉开）各自算一种。"""
    if shortcut.gesture in NO_BUTTON:
        return {shortcut.gesture}
    return set(button_parts(shortcut.button))


#: 滑动方向 → (本地坐标的哪根轴, 正负)
_SWIPE_AXES = {"right": (0, 1), "left": (0, -1), "up": (1, 1), "down": (1, -1),
               "forward": (2, 1), "back": (2, -1)}


def _swiped(shortcut: Shortcut, origin: Vec3, now: Vec3) -> bool:
    delta = [now[i] - origin[i] for i in range(3)]
    if shortcut.direction == "any":
        return math.hypot(*delta) >= shortcut.distance
    axis, sign = _SWIPE_AXES[shortcut.direction]
    return (delta[axis] * sign >= shortcut.distance
            and abs(delta[axis]) >= max(abs(v) for v in delta))


def _same_place(a: Shortcut, b: Shortcut) -> bool:
    return a.anchor == b.anchor and any(
        math.dist(pa, pb) < SAME_PLACE for pa, _r in a.copies() for pb, _r in b.copies())


class ZoneEngine:
    def __init__(self) -> None:
        self.hands = {hand: _Hand() for hand in HANDS}
        self._last_fire = -math.inf
        self._both: set[str] = set()       # 双手一起按过、还没松开的

    def reset(self) -> list[GestureEvent]:
        """跟踪或菜单打断：正在「按住生效」的要收尾。"""
        ended = [GestureEvent(STOP, hand, state.holding.action, state.holding.id)
                 for hand, state in self.hands.items() if state.holding is not None]
        self.hands = {hand: _Hand() for hand in HANDS}
        self._both.clear()
        return ended

    def holding(self, hand: str) -> bool:
        """这只手的扳机正被某个手势占着：别再当成点击或框选的起点。"""
        state = self.hands[hand]
        if state.holding is not None:
            return "trigger" in state.holding.button
        pending = state.pending
        return pending is not None and not pending.released and "trigger" in pending.button

    def inside(self, hand: str) -> set[str]:
        return set(self.hands[hand].inside)

    def _zones(self, hmd: Matrix34, position: Vec3, shortcuts: Sequence[Shortcut],
               hand: str) -> list[Shortcut]:
        """手这会儿算在哪些判定区里。

        几个区叠在一起、按的键又撞了时，清单里排在前面的赢；同一个地方的一起算（靠手势分），
        用不同键的互不相干。
        """
        found: list[Shortcut] = []
        for shortcut in shortcuts:
            if not (shortcut.enabled and shortcut.zoned) or shortcut.hand not in ("any", hand):
                continue
            value = ratio(shortcut, local_point(hmd, position, shortcut.anchor))
            if value > (EXIT_RATIO if shortcut.id in self.hands[hand].inside else 1.0):
                continue
            if all(_same_place(shortcut, first) or not (_keys(shortcut) & _keys(first))
                   for first in found):
                found.append(shortcut)
        return found

    def update(self, shortcuts: Sequence[Shortcut], hmd: Matrix34 | None,
               hands: Mapping[str, Vec3 | None], buttons: Mapping[str, Collection[str]],
               now: float) -> list[GestureEvent]:
        """只认在判定区里按下的键：先按着再抬手不会触发。"""
        events: list[GestureEvent] = []
        zones: dict[str, list[Shortcut]] = {}
        for hand in HANDS:
            position = hands.get(hand)
            zones[hand] = ([] if hmd is None or position is None
                           else self._zones(hmd, position, shortcuts, hand))
        for hand in HANDS:
            position = hands.get(hand)
            at = (None if hmd is None or position is None
                  else local_point(hmd, position, "head"))
            self._hand(hand, zones, set(buttons.get(hand) or ()), now, events, at)
        self._two(zones, buttons, now, events)
        return events

    def _fire(self, hand: str, shortcut: Shortcut, now: float,
              events: list[GestureEvent], kind: str = FIRE) -> None:
        self._last_fire = now
        events.append(GestureEvent(kind, hand, shortcut.action, shortcut.id))

    def _hand(self, hand: str, zones: Mapping[str, list[Shortcut]], down: set[str],
              now: float, events: list[GestureEvent],
              at: tuple[float, float, float] | None) -> None:
        state = self.hands[hand]
        group = zones[hand]
        ids = {s.id for s in group}
        cooled = now - self._last_fire >= COOLDOWN_S
        fresh = ids - state.inside
        if fresh:
            first = next(s for s in group if s.id in fresh)
            events.append(GestureEvent(ENTER, hand, first.action, first.id))
        state.since = {key: when for key, when in state.since.items() if key in ids}
        for shortcut in group:
            if shortcut.gesture == "touch" and shortcut.id in fresh and cooled:
                self._fire(hand, shortcut, now, events)
            elif shortcut.gesture == "dwell":
                since = state.since.setdefault(shortcut.id, now)
                if since >= 0 and now - since >= shortcut.hold_s:
                    state.since[shortcut.id] = -1.0        # 进来一次只算一次
                    self._fire(hand, shortcut, now, events)
        state.inside = ids
        edges = down - state.buttons
        previous, state.buttons = state.buttons, down

        if state.holding is not None:
            if not _down(down, state.holding.button):
                events.append(GestureEvent(STOP, hand, state.holding.action, state.holding.id))
                state.holding = None
            return
        if state.pending is not None:
            self._pending(hand, state, ids, edges, down, now, events, at)
            return
        self._press(hand, state, group, edges, down, previous, now, events)
        if state.pending is not None:
            state.pending.origin = at

    def _press(self, hand: str, state: _Hand, group: list[Shortcut], edges: set[str],
               down: set[str], previous: set[str], now: float,
               events: list[GestureEvent]) -> None:
        keyed = [s for s in group if s.gesture in ("press", "double", "long", "hold", "swipe")]
        chord = any(s.button == "trigger_grip" for s in keyed)
        button = ""
        if chord:
            if edges & {"trigger", "grip"} and _down(down, "trigger_grip"):
                button = "trigger_grip"
                state.armed.clear()
            else:
                for single in edges & {"trigger", "grip"}:
                    state.armed[single] = now
                for single, since in list(state.armed.items()):
                    if now - since >= CHORD_S or single not in down:
                        del state.armed[single]
                        button = button or single
        else:
            state.armed.clear()
        for name in sorted({s.button for s in keyed}):
            if button or name == "trigger_grip" or (chord and name in ("trigger", "grip")):
                continue
            if name in edges:
                button = name
        if not button or now - self._last_fire < COOLDOWN_S:
            return
        options = {s.gesture: s for s in reversed(keyed) if s.button == button}
        if not options:
            return
        if "hold" in options:
            state.holding = options["hold"]
            self._fire(hand, options["hold"], now, events, START)
        elif set(options) == {"press"}:
            self._fire(hand, options["press"], now, events)
        else:
            pending = state.pending = _Pending(button, now, options)
            if chord and not _down(down, button):          # 等组合键的时候已经松开了
                self._release(hand, state, pending, now, events)

    def _pending(self, hand: str, state: _Hand, ids: set[str], edges: set[str], down: set[str],
                 now: float, events: list[GestureEvent],
                 at: tuple[float, float, float] | None) -> None:
        pending = state.pending
        assert pending is not None
        still = any(s.id in ids for s in pending.options.values())
        if pending.released:                                # 等第二下
            second = (_down(down, pending.button)
                      and bool(edges & button_parts(pending.button)))
            if second and still:
                state.pending = None
                self._fire(hand, pending.options["double"], now, events)
            elif now - pending.since > pending.options["double"].hold_s:
                state.pending = None
                if "press" in pending.options:
                    self._fire(hand, pending.options["press"], now, events)
            return
        swipe = pending.options.get("swipe")
        if (swipe is not None and at is not None and pending.origin is not None
                and _down(down, pending.button) and _swiped(swipe, pending.origin, at)):
            state.pending = None                            # 滑出判定区也算
            self._fire(hand, swipe, now, events)
        elif not still and swipe is None:                   # 按着挪开了：不算
            state.pending = None
        elif not _down(down, pending.button):
            self._release(hand, state, pending, now, events)
        elif "long" in pending.options and now - pending.since >= pending.options["long"].hold_s:
            state.pending = None
            self._fire(hand, pending.options["long"], now, events)

    def _release(self, hand: str, state: _Hand, pending: _Pending, now: float,
                 events: list[GestureEvent]) -> None:
        if "double" in pending.options:
            pending.released = True
            return
        state.pending = None
        if "press" in pending.options:                      # 只有长按时，随手按一下不算
            self._fire(hand, pending.options["press"], now, events)

    def _two(self, zones: Mapping[str, list[Shortcut]],
             buttons: Mapping[str, Collection[str]], now: float,
             events: list[GestureEvent]) -> None:
        """双手都在同一个判定区里、都按着：算一次，松开一只手才能再来。"""
        left = {s.id: s for s in zones["left"] if s.gesture == "both"}
        ready = {key for key, s in left.items()
                 if any(other.id == key for other in zones["right"])
                 and all(_down(buttons.get(hand) or (), s.button) for hand in HANDS)}
        for key in ready - self._both:
            if now - self._last_fire >= COOLDOWN_S:
                self._fire("right", left[key], now, events)
        self._both = ready


#: 翻手腕：手离头多远算「举到眼前」（米）、手背朝向脸的夹角余弦、放下后多久才能再触发
FLIP_NEAR, FLIP_FAR = 0.15, 0.6
FLIP_FACING = 0.72                  # 约 44°
FLIP_REARM_S = 0.5


class WristFlip:
    """翻手腕（像看手表）：手举到眼前，手背（手柄带按键的那一面）朝向脸，停够时间就触发。

    判定只看手柄的姿态，不用按键。触发后要把手放下或转开一会儿才能再来。
    """

    def __init__(self) -> None:
        self._since: dict[tuple[str, str], float] = {}     # (条目, 手) → 开始朝向脸的时刻
        self._done: dict[tuple[str, str], float] = {}      # 触发过、等放下（0 = 还举着）

    def reset(self) -> None:
        self._since.clear()
        self._done.clear()

    @staticmethod
    def facing(hmd: Matrix34, hand: Matrix34) -> bool:
        """手在身前、离脸 15~60 厘米，且手柄顶面（+y）大致指向头。"""
        to_head = [hmd[r][3] - hand[r][3] for r in range(3)]
        dist = math.hypot(*to_head)
        if not FLIP_NEAR <= dist <= FLIP_FAR:
            return False
        if sum(-hmd[r][2] * -to_head[r] for r in range(3)) <= 0:    # 手得在头的前方
            return False
        top = [hand[r][1] for r in range(3)]
        return sum(top[r] * to_head[r] for r in range(3)) / dist >= FLIP_FACING

    def update(self, shortcuts: Sequence[Shortcut], hmd: Matrix34 | None,
               hands: Mapping[str, Matrix34 | None], now: float) -> list[GestureEvent]:
        events: list[GestureEvent] = []
        for shortcut in shortcuts:
            if shortcut.gesture != "flip" or not shortcut.enabled:
                continue
            for hand in HANDS:
                if shortcut.hand not in ("any", hand):
                    continue
                key = (shortcut.id, hand)
                matrix = hands.get(hand)
                on = hmd is not None and matrix is not None and self.facing(hmd, matrix)
                if not on:
                    self._since.pop(key, None)
                    if key in self._done:
                        self._done[key] = self._done[key] or now
                        if now - self._done[key] >= FLIP_REARM_S:
                            del self._done[key]
                    continue
                if key in self._done:
                    self._done[key] = 0.0              # 还举着：不重复触发
                    continue
                since = self._since.setdefault(key, now)
                if now - since >= shortcut.hold_s:
                    self._since.pop(key, None)
                    self._done[key] = 0.0
                    events.append(GestureEvent(FIRE, hand, shortcut.action, shortcut.id))
        return events


#: 两手相距不到这么远算「靠拢」，超过 `APART` 算「分开」（米）
TOGETHER = 0.3
APART = 0.45
#: 靠拢起手后至少拉开这么多才算数
PULL_MIN = 0.15

PULL = "pull"                  # 正在拉开：`span` 是两手此刻的距离
PULL_END = "pull_end"          # 拉开后松手
FOLD = "fold"                  # 从分开合到一起：收起


class TwoHandPull:
    """双手同时扣住扳机（或所选的键）：靠拢起手往两边拉 = 展开，分开起手往中间合 = 收起。

    `engaged` 为真时这两下按键归它，别再当成点击或别的手势。
    """

    def __init__(self) -> None:
        self.pull_min = PULL_MIN
        self.reset()

    def reset(self) -> None:
        self.engaged = False
        self._held = False
        self._start: float | None = None        # 起手时两手距离；None = 这一次不认
        self._pulling = False

    def update(self, hmd: Matrix34 | None, hands: Mapping[str, Vec3 | None],
               triggers: Mapping[str, bool]) -> tuple[str, float] | None:
        both = all(triggers.get(hand) for hand in HANDS)
        left, right = (hands.get(hand) for hand in HANDS)
        if not both:
            ended = self._pulling
            span = 0.0
            self._held = self._pulling = self.engaged = False
            self._start = None
            return (PULL_END, span) if ended else None
        if hmd is None or left is None or right is None:
            return None
        span = math.dist(tuple(left), tuple(right))
        if not self._held:                      # 刚凑齐两个扳机
            self._held = True
            ahead = all(sum(hmd[r][2] * (p[r] - hmd[r][3]) for r in range(3)) < 0
                        for p in (left, right))     # 两手都在身前
            self._start = span if ahead and (span < TOGETHER or span > APART) else None
            self.engaged = self._start is not None
            return None
        if self._start is None:
            return None
        if self._start < TOGETHER:
            self._pulling = self._pulling or span - self._start >= self.pull_min
            return (PULL, span) if self._pulling else None
        if span < TOGETHER:
            self._start = None                  # 只收一次
            return (FOLD, span)
        return None
