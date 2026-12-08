"""桌宠的脑子：该是什么心情、站在哪儿。不碰 Qt，时间和随机数都由外面给。

坐标是屏幕逻辑像素，`x, y` 是桌宠窗口左上角。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

#: 重力与走路（像素 / 秒）
GRAVITY = 2200.0
WALK_SPEED = 46.0
BOUNCE = 0.35
SLEEP_AFTER_S = 240.0
#: 空闲时隔多久考虑走两步
WANDER_S = (14.0, 40.0)
BLINK_S = (2.5, 6.0)
BLINK_LEN = 0.13
#: 事件引起的心情持续多久
HOLD = {"petted": 2.4, "poked": 1.2, "error": 4.0, "said": 3.5, "heard": 3.5,
        "thinking": 6.0, "listening": 2.0, "cheer": 3.0, "wave": 2.2}


@dataclass(frozen=True)
class Area:
    """桌宠左上角能到的范围。`bottom` 就是地面。"""

    left: float
    top: float
    right: float
    bottom: float

    def clamp(self, x: float, y: float) -> tuple[float, float]:
        return (min(max(x, self.left), max(self.left, self.right)),
                min(max(y, self.top), max(self.top, self.bottom)))


@dataclass(frozen=True)
class Pose:
    """画一帧需要的全部东西。量化过，两帧相同就不用重画。"""

    eyes: str = "open"          # open happy dots err sleep heart star shock wink
    look_x: float = 0.0         # -1..1
    look_y: float = 0.0
    bob: float = 0.0            # 身体上下浮动，角色坐标
    squash: float = 1.0         # 竖向压扁（落地、被摸）
    lean: float = 0.0           # 倾斜角度
    antenna: float = 0.0        # 天线摆动角度
    glow: float = 0.0           # 天线灯亮度 0..1
    glow_color: str = "red"     # red 麦克风 / blue 对方
    blush: bool = False
    zzz: float = -1.0           # <0 不画；否则是动画相位
    hearts: float = -1.0
    facing: int = 1             # 走路朝向


class PetBrain:
    def __init__(self, now: float = 0.0, rng: random.Random | None = None) -> None:
        self.rng = rng or random.Random()
        self.x = self.y = 0.0
        self.vx = self.vy = 0.0
        self.facing = 1
        self.gravity = True
        self.wander = True
        self.dragging = False
        self.mic_on = False
        self.speaker_on = False
        self.level = 0.0
        self.last_active = now
        self._until: dict[str, float] = {}
        self._landed = -10.0
        self._walk_to: float | None = None
        self._next_walk = now + self.rng.uniform(*WANDER_S)
        self._next_blink = now + self.rng.uniform(*BLINK_S)
        self._blink_until = 0.0

    # ---------- 外面发生了什么 ----------
    def _hold(self, name: str, now: float, seconds: float | None = None) -> None:
        self._until[name] = now + (HOLD[name] if seconds is None else seconds)
        self.wake(now)

    def wake(self, now: float) -> None:
        self.last_active = now

    def set_mic(self, on: bool, now: float, level: float = 0.0) -> None:
        if on != self.mic_on:
            self.wake(now)
        self.mic_on, self.level = on, max(0.0, min(1.0, level))
        if on:
            self.last_active = now

    def set_speaker(self, on: bool, now: float) -> None:
        if on != self.speaker_on:
            self.wake(now)
        self.speaker_on = on

    def caption(self, now: float, final: bool = False) -> None:
        """有人在说话：说着是听，定稿了就在想怎么翻。"""
        if final:
            self._until.pop("listening", None)
            self._hold("thinking", now)
        else:
            self._hold("listening", now)

    def translated(self, now: float, channel: str, seconds: float | None = None) -> None:
        self._until.pop("thinking", None)
        self._until.pop("error", None)
        self._hold("heard" if channel == "speaker" else "said", now, seconds)

    def error(self, now: float) -> None:
        self._until.pop("thinking", None)
        self._hold("error", now)

    def poke(self, now: float) -> None:
        self._hold("poked", now)
        if not self.dragging and self.gravity:
            self.vy = -360.0                    # 戳一下跳起来

    def pet(self, now: float) -> None:
        self._hold("petted", now)

    def cheer(self, now: float) -> None:
        self._hold("cheer", now)

    def wave(self, now: float) -> None:
        self._hold("wave", now)

    def sleep_now(self, now: float) -> None:
        self._until.clear()
        self._walk_to = None
        self.last_active = now - SLEEP_AFTER_S - 1

    # ---------- 拖拽 ----------
    def drag_start(self, now: float) -> None:
        self.dragging = True
        self.vx = self.vy = 0.0
        self._walk_to = None
        self.wake(now)

    def drag_to(self, x: float, y: float, dt: float = 0.016) -> None:
        if dt > 0:                              # 记下手速，松手时能甩出去
            self.vx = self.vx * 0.5 + (x - self.x) / dt * 0.5
            self.vy = self.vy * 0.5 + (y - self.y) / dt * 0.5
        self.x, self.y = x, y

    def drag_end(self, now: float) -> None:
        self.dragging = False
        self.vx = max(-900.0, min(900.0, self.vx))
        self.vy = max(-900.0, min(900.0, self.vy))
        if not self.gravity:
            self.vx = self.vy = 0.0
        self.wake(now)

    # ---------- 时间 ----------
    def active(self, name: str, now: float) -> bool:
        return self._until.get(name, 0.0) > now

    def mood(self, now: float) -> str:
        if self.dragging:
            return "dragged"
        if self.active("poked", now):             # 被戳会蹦起来：空中也还是那张俏皮脸
            return "poked"
        if self.airborne:
            return "falling"
        for name in ("petted", "error", "cheer", "said", "heard", "listening",
                     "thinking", "wave"):
            if self.active(name, now):
                return name
        if self.mic_on:
            return "listening"
        if self._walk_to is not None:
            return "walking"
        if not self.speaker_on and now - self.last_active >= SLEEP_AFTER_S:
            return "sleeping"
        return "idle"

    @property
    def airborne(self) -> bool:
        return abs(self.vy) > 1.0 or abs(self.vx) > 40.0

    def tick(self, now: float, dt: float, area: Area) -> None:
        dt = max(0.0, min(0.1, dt))             # 电脑睡过一觉回来别飞出去
        if now >= self._next_blink:
            self._blink_until = now + BLINK_LEN
            self._next_blink = now + self.rng.uniform(*BLINK_S)
        if self.dragging:
            return
        if self.gravity and (self.y < area.bottom - 0.5 or self.vy < 0 or abs(self.vx) > 1):
            self._fall(now, dt, area)
        else:
            if self.gravity:
                self.y = area.bottom
            self.vx = self.vy = 0.0
            self._stroll(now, dt, area)
        self.x, self.y = area.clamp(self.x, self.y)

    def _fall(self, now: float, dt: float, area: Area) -> None:
        self.vy += GRAVITY * dt
        self.x += self.vx * dt
        self.y += self.vy * dt
        self.vx *= max(0.0, 1.0 - 1.6 * dt)
        if self.x <= area.left or self.x >= area.right:
            self.vx = -self.vx * BOUNCE         # 撞到屏幕边弹回来
        if self.y >= area.bottom:
            self.y = area.bottom
            self._landed = now
            if self.vy > 420:
                self.vy = -self.vy * BOUNCE
            else:
                self.vx = self.vy = 0.0

    def _stroll(self, now: float, dt: float, area: Area) -> None:
        busy = any(self.active(n, now) for n in HOLD) or self.mic_on
        if busy or not self.wander or now - self.last_active >= SLEEP_AFTER_S:
            self._walk_to = None
            self._next_walk = max(self._next_walk, now + 5.0)
            return
        if self._walk_to is None:
            if now < self._next_walk or area.right <= area.left:
                return
            step = self.rng.uniform(60.0, 260.0) * self.rng.choice((-1, 1))
            target = min(max(self.x + step, area.left), area.right)
            if abs(target - self.x) < 20:
                target = min(max(self.x - step, area.left), area.right)
            self._walk_to = target
        delta = self._walk_to - self.x
        self.facing = 1 if delta >= 0 else -1
        if abs(delta) <= WALK_SPEED * dt:
            self.x = self._walk_to
            self._walk_to = None
            self._next_walk = now + self.rng.uniform(*WANDER_S)
        else:
            self.x += math.copysign(WALK_SPEED * dt, delta)

    # ---------- 画什么 ----------
    def pose(self, now: float, look: tuple[float, float] = (0.0, 0.0)) -> Pose:
        mood = self.mood(now)
        eyes, blush, bob, squash, lean, antenna = "open", False, 0.0, 1.0, 0.0, 0.0
        glow, color, zzz, hearts = 0.0, "red", -1.0, -1.0
        look_x, look_y = look
        bob = math.sin(now * 2.2) * 3.0                     # 呼吸
        if mood == "dragged":
            eyes, lean, antenna, bob = "shock", math.sin(now * 9) * 4, math.sin(now * 14) * 16, 0.0
        elif mood == "falling":
            eyes, antenna, bob = "shock", -14.0 * self.facing, 0.0
            squash = 1.04
        elif mood == "petted":
            eyes, blush, hearts = "heart", True, (now * 0.8) % 1.0
            squash = 1.0 + math.sin(now * 9) * 0.03
        elif mood == "poked":
            eyes, blush = "wink", True
        elif mood == "error":
            eyes, lean, look_x = "err", math.sin(now * 6) * 2, 0.0
        elif mood == "cheer":
            eyes, blush = "star", True
            bob = -abs(math.sin(now * 7)) * 12
        elif mood in ("said", "heard"):
            eyes, blush = "happy", True
            bob = -abs(math.sin(now * 6)) * 5
            color, glow = ("blue", 0.8) if mood == "heard" else ("red", 0.0)
        elif mood == "wave":
            eyes, blush, lean = "happy", True, math.sin(now * 8) * 6
        elif mood == "thinking":
            eyes, antenna = "dots", math.sin(now * 5) * 12
        elif mood == "listening":
            eyes = "open"
            antenna = math.sin(now * 6) * (4 + 10 * self.level)
            squash = 1.0 + 0.04 * self.level
        elif mood == "walking":
            bob = -abs(math.sin(now * 9)) * 7
            lean = math.sin(now * 9) * 3
            look_x, look_y = float(self.facing), 0.0
        elif mood == "sleeping":
            eyes, zzz = "sleep", (now * 0.45) % 1.0
            bob = math.sin(now * 1.2) * 4
            look_x = look_y = 0.0
        if self.mic_on:
            glow, color = 0.55 + 0.45 * self.level, "red"
        elif self.speaker_on and not glow:
            glow, color = 0.45, "blue"
        since = now - self._landed
        if 0 <= since < 0.22:
            squash = 1.0 - 0.18 * math.sin(math.pi * since / 0.22)
        if eyes == "open" and now < self._blink_until:
            eyes = "sleep"
        return Pose(eyes, round(look_x, 1), round(look_y, 1), round(bob), round(squash, 2),
                    round(lean), round(antenna / 2) * 2.0, round(glow, 1), color, blush,
                    round(zzz, 2) if zzz >= 0 else -1.0,
                    round(hearts, 2) if hearts >= 0 else -1.0, self.facing)
