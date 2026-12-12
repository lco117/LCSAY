"""手柄手势：手抬到耳边或额头前 + 扳机。纯判定，喂位置和扳机状态，吐事件。

- 耳边 + 扳机：开始 / 结束说话（主热键）
- 额头前扣住扳机约半秒：VR 里框选翻译（随手扣一下不算：摸头、贴脸时手常在这儿）
- 头顶上方 + 扳机：在游戏里叫出 / 收起软件窗口
- 双手靠拢扣住扳机再拉开 / 分开扣住再合拢：同上，拉开时两手距离决定窗口大小

坐标用 OpenVR 的约定：米；头显本地系 +x 右、+y 上、-z 前。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

HANDS = ("left", "right")
#: 两只耳朵在头显本地系里的位置（瞳孔中点略往后、略往下）
EARS = ((-0.09, -0.03, 0.09), (0.09, -0.03, 0.09))
#: 额头正前方：像手搭凉棚那样把手柄举到眉前
FOREHEAD = (0.0, 0.05, -0.15)
#: 头顶上方：把手举过头
TOP = (0.0, 0.3, 0.0)
TOP_RADIUS = 0.2
#: 离开判定圈比进入宽这么多倍：手在边界上轻微晃动不会反复进出
EXIT_RATIO = 1.3
COOLDOWN_S = 0.8
#: 额头前要扣住扳机这么久才算
BROW_HOLD_S = 0.5

ENTER = "enter"                # 手刚进到判定圈（给一下震动，让人知道扣扳机有效了）
FIRE = "fire"                  # 在判定圈里扣下了扳机

EAR = "ear"
BROW = "forehead"
OVERHEAD = "top"

Matrix34 = Sequence[Sequence[float]]
Vec3 = Sequence[float]


@dataclass(frozen=True)
class GestureEvent:
    kind: str
    hand: str
    target: str = EAR


def to_world(hmd: Matrix34, point: Vec3) -> tuple[float, float, float]:
    x, y, z = (sum(hmd[r][c] * point[c] for c in range(3)) + hmd[r][3] for r in range(3))
    return x, y, z


def ear_positions(hmd: Matrix34) -> list[tuple[float, float, float]]:
    """两只耳朵的世界坐标。"""
    return [to_world(hmd, ear) for ear in EARS]


def forehead_position(hmd: Matrix34) -> tuple[float, float, float]:
    return to_world(hmd, FOREHEAD)


def top_position(hmd: Matrix34) -> tuple[float, float, float]:
    return to_world(hmd, TOP)


def top_distance(hmd: Matrix34, hand: Vec3) -> float:
    return math.dist(top_position(hmd), tuple(hand))


def ear_distance(hmd: Matrix34, hand: Vec3) -> float:
    return min(math.dist(ear, tuple(hand)) for ear in ear_positions(hmd))


def forehead_distance(hmd: Matrix34, hand: Vec3) -> float:
    return math.dist(forehead_position(hmd), tuple(hand))


class EarGesture:
    """耳边、额头、头顶三个判定圈。半径 `<= 0` 表示不认那一个。

    圈有交叠时，手归「按半径折算更近」的那个，同一时刻只在一个圈里。
    """

    def __init__(self, radius: float = 0.22, forehead_radius: float = 0.0,
                 top_radius: float = 0.0) -> None:
        self.radius = float(radius)
        self.forehead_radius = float(forehead_radius)
        self.top_radius = float(top_radius)
        self.zone: dict[str, str | None] = dict.fromkeys(HANDS, None)
        self._pressed = dict.fromkeys(HANDS, False)
        self._brow_since: dict[str, float | None] = dict.fromkeys(HANDS, None)
        self._last_fire = -math.inf

    @property
    def near(self) -> dict[str, bool]:
        """哪只手在耳边。"""
        return {hand: zone == EAR for hand, zone in self.zone.items()}

    def holding(self, hand: str) -> bool:
        """这只手正在额头前扣着、还没到时间：这下扳机先别给别处用。"""
        return self._brow_since[hand] is not None

    def reset(self) -> None:
        self.zone = dict.fromkeys(HANDS, None)
        self._pressed = dict.fromkeys(HANDS, False)
        self._brow_since = dict.fromkeys(HANDS, None)

    def _zone(self, hmd: Matrix34, position: Vec3, current: str | None) -> str | None:
        best: tuple[float, str] | None = None
        for target, radius, distance in (
                (EAR, self.radius, ear_distance),
                (BROW, self.forehead_radius, forehead_distance),
                (OVERHEAD, self.top_radius, top_distance)):
            if radius <= 0:
                continue
            limit = radius * (EXIT_RATIO if current == target else 1.0)
            ratio = distance(hmd, position) / limit
            if ratio <= 1.0 and (best is None or ratio < best[0]):
                best = (ratio, target)
        return best[1] if best else None

    def update(self, hmd: Matrix34 | None, hands: Mapping[str, Vec3 | None],
               triggers: Mapping[str, bool], now: float) -> list[GestureEvent]:
        """只认在判定圈里扣下的扳机：先扣着扳机再抬手不会触发。额头那个圈要扣住不放。"""
        events: list[GestureEvent] = []
        for hand in HANDS:
            position = hands.get(hand)
            pressed = bool(triggers.get(hand))
            edge = pressed and not self._pressed[hand]
            self._pressed[hand] = pressed
            if hmd is None or position is None:     # 跟踪丢了：当作不在判定圈里
                self.zone[hand] = self._brow_since[hand] = None
                continue
            zone = self._zone(hmd, position, self.zone[hand])
            if zone is not None and zone != self.zone[hand]:
                events.append(GestureEvent(ENTER, hand, zone))
            self.zone[hand] = zone
            fire = False
            if zone is not None and edge and now - self._last_fire >= COOLDOWN_S:
                if zone == BROW:
                    self._brow_since[hand] = now
                else:
                    fire = True
            since = self._brow_since[hand]
            if since is not None:
                if not pressed or zone != BROW:     # 松手或挪开了：不算
                    self._brow_since[hand] = None
                elif now - since >= BROW_HOLD_S:
                    self._brow_since[hand] = None
                    fire = True
            if fire and zone is not None:
                self._last_fire = now
                events.append(GestureEvent(FIRE, hand, zone))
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
    """双手同时扣住扳机：靠拢起手往两边拉 = 展开，分开起手往中间合 = 收起。

    `engaged` 为真时这两下扳机归它，别再当成点击或别的手势。
    """

    def __init__(self) -> None:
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
            self._pulling = self._pulling or span - self._start >= PULL_MIN
            return (PULL, span) if self._pulling else None
        if span < TOGETHER:
            self._start = None                  # 只收一次
            return (FOLD, span)
        return None
