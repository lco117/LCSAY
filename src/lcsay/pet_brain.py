"""桌宠的脑子：该是什么心情、站在哪儿。不碰 Qt，时间和随机数都由外面给。

坐标是屏幕逻辑像素，`x, y` 是桌宠窗口左上角。
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass

#: 重力与走路（像素 / 秒）
GRAVITY = 2200.0
WALK_SPEED = 46.0
#: 飞行：速度上限、撞完还剩这么快才弹（否则贴住）、每个子步最多走多远（免得穿过窗口边）
MAX_SPEED = 5000.0
REST_SPEED = 120.0
HOP_SPEED = 900.0                           # 自由落体前在地上先蹦起来的初速
STEP_PX = 16.0
#: 松手时拿最后这么长一段手的轨迹算速度
THROW_WINDOW_S = 0.09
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
class Obstacle:
    """桌面上一扇别的窗口。列表按层叠顺序排，靠前的盖着靠后的。"""

    key: int
    left: float
    top: float
    right: float
    bottom: float

    def contains(self, x: float, y: float) -> bool:
        return self.left < x < self.right and self.top < y < self.bottom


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


def _hop(now: float, speed: float, height: float) -> float:
    return -abs(math.sin(now * speed)) * height


def _sway(now: float, speed: float, amount: float) -> float:
    return math.sin(now * speed) * amount


#: 手动点的动作 → 这一刻的样子（没给的项用默认）。名字和 `avatar_state.ACTS` 一一对应
ACT_POSES: dict[str, Callable[[float], dict]] = {
    "Idle": lambda t: {},
    "Hi": lambda t: {"eyes": "happy", "blush": True, "lean": _sway(t, 8, 7)},
    "Ok": lambda t: {"eyes": "happy", "bob": _hop(t, 7, 6)},
    "Huh": lambda t: {"eyes": "shock", "lean": 12.0, "antenna": _sway(t, 3, 14)},
    "Translating": lambda t: {"eyes": "dots", "antenna": _sway(t, 5, 12)},
    "Again": lambda t: {"eyes": "dots", "lean": -10.0, "look_y": -1.0},
    "Love": lambda t: {"eyes": "heart", "blush": True, "hearts": (t * 0.8) % 1.0,
                       "squash": 1.0 + _sway(t, 9, 0.03)},
    "Cry": lambda t: {"eyes": "err", "bob": _sway(t, 12, 3), "look_y": 1.0},
    "Angry": lambda t: {"eyes": "err", "blush": True, "lean": _sway(t, 30, 4), "glow": 1.0},
    "Shock": lambda t: {"eyes": "shock", "bob": -10.0, "squash": 1.12,
                        "antenna": _sway(t, 20, 16)},
    "Awesome": lambda t: {"eyes": "star", "blush": True, "bob": _hop(t, 6, 8)},
    "Sleep": lambda t: {"eyes": "sleep", "zzz": (t * 0.45) % 1.0, "bob": _sway(t, 1.2, 4),
                        "look_x": 0.0, "look_y": 0.0},
    "Wink": lambda t: {"eyes": "wink", "blush": True, "lean": 5.0},
    "Recording": lambda t: {"glow": 0.55 + abs(_sway(t, 4, 0.45)), "antenna": _sway(t, 6, 8)},
    "Talk": lambda t: {"eyes": "happy", "squash": 1.0 + _sway(t, 14, 0.05)},
    "Peek": lambda t: {"lean": 16.0, "look_x": 1.0, "squash": 0.94},
    "Wave": lambda t: {"eyes": "happy", "lean": _sway(t, 8, 12), "antenna": _sway(t, 8, 10)},
    "Cheer": lambda t: {"eyes": "star", "blush": True, "bob": _hop(t, 7, 16)},
    "Clap": lambda t: {"eyes": "happy", "squash": 1.0 - abs(_sway(t, 10, 0.08))},
    "Dance": lambda t: {"eyes": "happy", "blush": True, "lean": _sway(t, 6, 16),
                        "bob": _hop(t, 6, 9)},
    "Spin": lambda t: {"eyes": "star", "lean": (t * 540.0) % 360.0, "bob": -8.0},
    "Dizzy": lambda t: {"eyes": "err", "lean": _sway(t, 3, 18), "antenna": (t * 90) % 32 - 16},
    "Shy": lambda t: {"eyes": "sleep", "blush": True, "lean": _sway(t, 2, 6), "squash": 0.94},
    "Sad": lambda t: {"eyes": "sleep", "squash": 0.9, "antenna": -16.0, "look_y": 1.0},
    "Smug": lambda t: {"eyes": "wink", "lean": -9.0, "squash": 1.05},
    "Listening": lambda t: {"antenna": _sway(t, 6, 8), "glow": 0.7},
    "Loading": lambda t: {"eyes": "dots", "glow": 0.3 + abs(_sway(t, 3, 0.6)), "color": "blue"},
    "Jump": lambda t: {"eyes": "happy", "bob": _hop(t, 4, 26),
                       "squash": 1.0 + _sway(t, 8, 0.07)},
    "LookAround": lambda t: {"look_x": _sway(t, 2.2, 1.0), "lean": _sway(t, 2.2, 4)},
    "Translated": lambda t: {"eyes": "happy", "blush": True, "bob": _hop(t, 6, 5)},
}


class PetBrain:
    def __init__(self, now: float = 0.0, rng: random.Random | None = None) -> None:
        self.rng = rng or random.Random()
        self.x = self.y = 0.0
        self.vx = self.vy = 0.0
        self.facing = 1
        self.gravity = True
        self.wander = True
        self.dragging = False
        # 手感，由设置给
        self.bounce = 0.55                  # 撞完还剩几成速度
        self.inertia = 0.6                  # 0 很快停下，1 滑很久
        self.weight = 1.0                   # 重力倍数
        self.wraps = 0                      # 掉出屏幕底后从顶上出来几次才落地
        self.size = (1.0, 1.0)
        self.obstacles: list[Obstacle] = []
        self.wraps_left = 0
        self._dropping = False              # 「自由落体」：没开重力也往下掉到停
        self._ghosts: set[int] = set()      # 这次下落要穿过去的窗口
        self._trail: list[tuple[float, float, float]] = []
        self.mic_on = False
        self.speaker_on = False
        self.level = 0.0
        self.last_active = now
        self._until: dict[str, float] = {}
        self._act = "Idle"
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
        if not self.dragging and self.gravity and not self.airborne:
            self.vy = -360.0                    # 戳一下跳起来

    def pet(self, now: float) -> None:
        self._hold("petted", now)

    def cheer(self, now: float) -> None:
        self._hold("cheer", now)

    def wave(self, now: float) -> None:
        self._hold("wave", now)

    def act(self, name: str, now: float, seconds: float) -> None:
        """做一个指定的动作 / 表情（`ACT_POSES` 里的名字）。"""
        self._act = name if name in ACT_POSES else "Idle"
        self._until.clear()
        self._walk_to = None
        self._hold("act", now, seconds)

    def sleep_now(self, now: float) -> None:
        self._until.clear()
        self._walk_to = None
        self.last_active = now - SLEEP_AFTER_S - 1

    # ---------- 拖拽与抛出 ----------
    def drag_start(self, now: float) -> None:
        self.dragging = True
        self.vx = self.vy = 0.0
        self._walk_to = None
        self._settle()
        self._trail = [(0.0, self.x, self.y)]
        self.wake(now)

    def drag_to(self, x: float, y: float, dt: float = 0.016) -> None:
        """记下手的轨迹，松手时按最后一小段的速度甩出去。"""
        at = self._trail[-1][0] + max(0.0, dt) if self._trail else 0.0
        self._trail.append((at, x, y))
        while len(self._trail) > 2 and at - self._trail[1][0] >= THROW_WINDOW_S:
            self._trail.pop(0)
        self.x, self.y = x, y

    def drag_end(self, now: float, still: bool = False) -> None:
        """`still`：手停住了才松开，不算甩。"""
        self.dragging = False
        self.vx = self.vy = 0.0
        if not still and len(self._trail) >= 2:
            (t0, x0, y0), (t1, x1, y1) = self._trail[0], self._trail[-1]
            if t1 - t0 >= 0.008:
                self.vx, self.vy = (x1 - x0) / (t1 - t0), (y1 - y0) / (t1 - t0)
                self._limit_speed()
        self._trail = []
        # 穿越次数对所有松手都算：开着重力，松手就掉；没开重力，只有甩出去在飘的才算
        self.wraps_left = self.wraps if (self.gravity or self.vx or self.vy) else 0
        self.wake(now)

    def free_fall(self, now: float, area: Area) -> None:
        """从现在的位置掉下去。已经站在地上就先回到屏幕顶，站在窗口上就穿过它。"""
        self._settle()
        self._walk_to = None
        support = self.support()
        if support is not None:
            self._ghosts.add(support.key)
        self.wraps_left = self.wraps
        self._dropping = True
        self.vx, self.vy = 0.0, 60.0
        if support is None and not self.wraps and self.y >= area.bottom - 0.5:
            self.vy = -HOP_SPEED                # 本来就在地上又不穿越：蹦起来再落下，别凭空消失
        self.wake(now)

    def _settle(self) -> None:
        self.wraps_left = 0
        self._dropping = False
        self._ghosts.clear()

    def _limit_speed(self) -> None:
        speed = math.hypot(self.vx, self.vy)
        if speed > MAX_SPEED:
            self.vx, self.vy = self.vx * MAX_SPEED / speed, self.vy * MAX_SPEED / speed

    # ---------- 别的窗口 ----------
    def _covered(self, index: int, x: float, y: float) -> bool:
        """这个点是不是被层叠在上面的窗口挡住了（看不见的边不该弹人）。"""
        return any(o.contains(x, y) for o in self.obstacles[:index])

    def support(self) -> Obstacle | None:
        """脚底下踩着的窗口。"""
        width, height = self.size
        for index, o in enumerate(self.obstacles):
            if (o.key not in self._ghosts and abs(self.y + height - o.top) <= 2.0
                    and self.x + width * 0.25 < o.right and self.x + width * 0.75 > o.left
                    and not self._covered(index, self.x + width / 2, o.top + 0.5)):
                return o
        return None

    def _hit(self, nx: float, ny: float) -> Obstacle | None:
        """从当前位置挪到 (nx, ny) 会撞上哪扇窗。本来就在窗口范围里的不算。"""
        width, height = self.size
        for index, o in enumerate(self.obstacles):
            if o.key in self._ghosts:
                continue
            inside = (self.x < o.right and self.x + width > o.left
                      and self.y < o.bottom and self.y + height > o.top)
            if inside or not (nx < o.right and nx + width > o.left
                              and ny < o.bottom and ny + height > o.top):
                continue
            if nx != self.x:
                edge_x = o.left + 0.5 if nx > self.x else o.right - 0.5
                edge_y = (max(ny, o.top) + min(ny + height, o.bottom)) / 2
            else:
                edge_x = (max(nx, o.left) + min(nx + width, o.right)) / 2
                edge_y = o.top + 0.5 if ny > self.y else o.bottom - 0.5
            if not self._covered(index, edge_x, edge_y):
                return o
        return None

    def _rebound(self, speed: float) -> float:
        back = -speed * self.bounce
        return back if abs(back) >= REST_SPEED else 0.0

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
        if self.active("act", now):
            return "act"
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

    @property
    def moving(self) -> bool:
        return abs(self.vy) > 1.0 or abs(self.vx) > 1.0 or self.wraps_left > 0

    def tick(self, now: float, dt: float, area: Area) -> None:
        dt = max(0.0, min(0.1, dt))             # 电脑睡过一觉回来别飞出去
        if now >= self._next_blink:
            self._blink_until = now + BLINK_LEN
            self._next_blink = now + self.rng.uniform(*BLINK_S)
        if self.dragging:
            return
        support = self.support()
        falls = self.gravity or self._dropping
        floating = falls and support is None and self.y < area.bottom - 0.5
        if self.moving or floating:
            self._fly(now, dt, area, falls)
            return
        self._settle()
        self.vx = self.vy = 0.0
        if self.gravity:
            self.y = support.top - self.size[1] if support else area.bottom
        if support is not None:                 # 在窗口顶上只在这扇窗的宽度里走
            width = self.size[0]
            area = Area(max(area.left, support.left - width * 0.25), area.top,
                        min(area.right, support.right - width * 0.75), area.bottom)
        self._stroll(now, dt, area)
        if support is None:
            self.x, self.y = area.clamp(self.x, self.y)

    def _fly(self, now: float, dt: float, area: Area, falls: bool) -> None:
        fastest = max(abs(self.vx), abs(self.vy) + GRAVITY * self.weight * dt)
        steps = max(1, min(24, math.ceil(fastest * dt / STEP_PX)))
        h = dt / steps
        slip = min(1.0, max(0.0, self.inertia))
        drag = 2.2 - 2.15 * slip                # 空气阻力
        friction = 2600.0 - 2300.0 * slip       # 贴着地面滑时的摩擦
        for _ in range(steps):
            if falls:
                self.vy += GRAVITY * self.weight * h
            decay = max(0.0, 1.0 - drag * h)
            self.vx *= decay
            self.vy *= decay
            self._limit_speed()
            self._move_x(self.x + self.vx * h, area)
            if self._move_y(now, self.y + self.vy * h, area):
                slow = friction * h
                self.vx = 0.0 if abs(self.vx) <= slow else self.vx - math.copysign(slow, self.vx)
                if not self.vx and not self.vy:
                    self._settle()
                    return
        if not falls and math.hypot(self.vx, self.vy) < 30.0:
            self.vx = self.vy = 0.0             # 没有重力：飘到快停就停住
            self._settle()

    def _move_x(self, nx: float, area: Area) -> None:
        if not self.wraps_left:
            wall = self._hit(nx, self.y)
            if wall is not None:
                nx = wall.left - self.size[0] if self.vx > 0 else wall.right
                self.vx = self._rebound(self.vx)
        right = max(area.left, area.right)
        if nx <= area.left and self.vx < 0:
            nx, self.vx = area.left, self._rebound(self.vx)
        elif nx >= right and self.vx > 0:
            nx, self.vx = right, self._rebound(self.vx)
        self.x = nx

    def _move_y(self, now: float, ny: float, area: Area) -> bool:
        """竖直走一步；返回这一步有没有踩在地面或窗口顶上。"""
        height = self.size[1]
        if self.wraps_left and self.vy > 0 and ny > area.bottom + height:
            self.wraps_left -= 1                # 掉出屏幕底，从顶上出来
            self.y = area.top - height
            return False
        landing = None
        if not self.wraps_left:
            wall = self._hit(self.x, ny)
            if wall is not None:
                if self.vy > 0:
                    landing = wall.top - height
                else:
                    ny, self.vy = wall.bottom, self._rebound(self.vy)
            if landing is None and ny >= area.bottom and self.vy >= 0:
                landing = area.bottom
        if landing is not None:
            if self.vy > REST_SPEED:
                self._landed = now
                self.vx *= 0.9
            self.y, self.vy = landing, self._rebound(self.vy)
            return not self.vy
        if ny <= area.top and self.vy < 0:
            ny, self.vy = area.top, self._rebound(self.vy)
        self.y = ny
        return False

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
        if mood == "act":
            look = ACT_POSES[self._act](now)
            eyes, blush = look.get("eyes", "open"), look.get("blush", False)
            bob, squash = look.get("bob", bob), look.get("squash", 1.0)
            lean, antenna = look.get("lean", 0.0), look.get("antenna", 0.0)
            zzz, hearts = look.get("zzz", -1.0), look.get("hearts", -1.0)
            glow, color = look.get("glow", 0.0), look.get("color", "red")
            look_x, look_y = look.get("look_x", look_x), look.get("look_y", look_y)
        elif mood == "dragged":
            eyes, lean, antenna, bob = "shock", math.sin(now * 9) * 4, math.sin(now * 14) * 16, 0.0
        elif mood == "falling":
            eyes, antenna, bob = "shock", -14.0 * self.facing, 0.0
            squash = 1.04
            lean = max(-18.0, min(18.0, self.vx / 90.0))      # 顺着飞的方向歪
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
