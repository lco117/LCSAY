"""「手柄抬到耳边 + 扳机」：纯判定，喂位置和扳机状态，吐事件。

坐标用 OpenVR 的约定：米；头显本地系 +x 右、+y 上、-z 前。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

HANDS = ("left", "right")
#: 两只耳朵在头显本地系里的位置（瞳孔中点略往后、略往下）
EARS = ((-0.09, -0.03, 0.09), (0.09, -0.03, 0.09))
#: 离开判定圈比进入宽这么多倍：手在边界上轻微晃动不会反复进出
EXIT_RATIO = 1.3
COOLDOWN_S = 0.8

ENTER = "enter"                # 手刚进到耳边（给一下震动，让人知道扣扳机有效了）
FIRE = "fire"                  # 在耳边扣下了扳机

Matrix34 = Sequence[Sequence[float]]
Vec3 = Sequence[float]


@dataclass(frozen=True)
class GestureEvent:
    kind: str
    hand: str


def ear_positions(hmd: Matrix34) -> list[tuple[float, float, float]]:
    """两只耳朵的世界坐标。"""
    found = []
    for ear in EARS:
        x, y, z = (sum(hmd[r][c] * ear[c] for c in range(3)) + hmd[r][3] for r in range(3))
        found.append((x, y, z))
    return found


def ear_distance(hmd: Matrix34, hand: Vec3) -> float:
    return min(math.dist(ear, tuple(hand)) for ear in ear_positions(hmd))


class EarGesture:
    def __init__(self, radius: float = 0.22) -> None:
        self.radius = float(radius)
        self.near = dict.fromkeys(HANDS, False)
        self._pressed = dict.fromkeys(HANDS, False)
        self._last_fire = -math.inf

    def reset(self) -> None:
        self.near = dict.fromkeys(HANDS, False)
        self._pressed = dict.fromkeys(HANDS, False)

    def update(self, hmd: Matrix34 | None, hands: Mapping[str, Vec3 | None],
               triggers: Mapping[str, bool], now: float) -> list[GestureEvent]:
        """只认扳机的「按下那一刻」：先扣着扳机再抬手不会触发。"""
        events: list[GestureEvent] = []
        for hand in HANDS:
            position = hands.get(hand)
            pressed = bool(triggers.get(hand))
            edge = pressed and not self._pressed[hand]
            self._pressed[hand] = pressed
            if hmd is None or position is None:     # 跟踪丢了：当作不在耳边
                self.near[hand] = False
                continue
            limit = self.radius * (EXIT_RATIO if self.near[hand] else 1.0)
            near = ear_distance(hmd, position) <= limit
            if near and not self.near[hand]:
                events.append(GestureEvent(ENTER, hand))
            self.near[hand] = near
            if near and edge and now - self._last_fire >= COOLDOWN_S:
                self._last_fire = now
                events.append(GestureEvent(FIRE, hand))
        return events
