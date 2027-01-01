"""VR 快捷键：功能 × 手势 × 按键 × 位置。数据与几何，不碰 SteamVR 和界面。

位置按 Unity 的习惯记（界面上调的就是这几个数）：相对头显，米，x 右、y 上、z **前**；
旋转是欧拉角（度），顺序和 Unity 一样（先 Z、再 X、最后 Y）；大小是半径（半边长）。
OpenVR 的头显本地系是 -z 朝前，换算只在 `local_point` / `world_point` 里做。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

Vec3 = tuple[float, float, float]
Matrix34 = Sequence[Sequence[float]]
Mat3 = tuple[Vec3, Vec3, Vec3]

#: (值, 界面上的中文)
ACTIONS = (("talk", "开始 / 结束说话"), ("ocr", "框选翻译画面文字"),
           ("window", "叫出 / 收起软件窗口"), ("speaker", "开关扬声器通道"),
           ("tts", "开关同声传译"), ("tts_stop", "停止朗读"),
           ("clear", "清空聊天气泡"), ("scene", "切到下一个场景"),
           ("repeat", "重发上一句气泡"), ("recall", "再看一眼刚才的字幕"),
           ("phrase1", "发第 1 条常用语"), ("phrase2", "发第 2 条常用语"),
           ("phrase3", "发第 3 条常用语"))
GESTURES = (("press", "按一下"), ("double", "连按两下"), ("long", "长按"),
            ("hold", "按住生效，松开结束"), ("touch", "手伸进去就触发"), ("dwell", "手停在里面"),
            ("both", "双手都放进去一起按"), ("swipe", "按住滑动"), ("pull", "双手扣住拉开 / 合拢"),
            ("flip", "翻手腕（像看手表那样把手背转向自己）"))
BUTTONS = (("trigger", "扳机"), ("grip", "抓握"), ("trigger_grip", "扳机 + 抓握"),
           ("a", "A / X 键"), ("b", "B / Y 键"), ("stick", "按下摇杆"),
           ("stick_up", "摇杆往上推"), ("stick_down", "摇杆往下推"),
           ("stick_left", "摇杆往左推"), ("stick_right", "摇杆往右推"),
           ("trackpad", "按下触摸板"))
#: 滑动方向（相对头：上下左右前后）
DIRECTIONS = (("any", "任意方向"), ("up", "往上"), ("down", "往下"), ("left", "往左"),
              ("right", "往右"), ("forward", "往前"), ("back", "往后"))
HANDS = (("any", "哪只手都行"), ("left", "只认左手"), ("right", "只认右手"))
ANCHORS = (("head", "跟着头（抬头低头一起动）"), ("body", "跟着身体（只跟着转身）"))
SHAPES = (("sphere", "椭球"), ("box", "方盒"), ("capsule", "胶囊"))
#: 只对某个功能有意义的手势
GESTURE_ONLY = {"hold": "talk", "pull": "window"}
#: 要填「时间」的手势与默认值（秒）：长按多久、停多久、两下最多隔多久
TIMED = {"long": 0.5, "dwell": 1.0, "double": 0.4, "flip": 0.4}
#: 要填「距离」的手势与默认值（米）：滑多远、拉开多少
DISTANCED = {"swipe": 0.2, "pull": 0.15}
#: 不看按键的手势
NO_BUTTON = ("touch", "dwell", "flip")

POS_LIMIT = 1.5
SIZE_MIN, SIZE_MAX = 0.03, 0.6
#: 离开判定区比进入宽这么多倍：手在边界上轻微晃动不会反复进出
EXIT_RATIO = 1.3

#: 位置预设：(名字, 中心, 左右镜像, 跟随)
PRESETS: tuple[tuple[str, Vec3, bool, str], ...] = (
    ("两边耳朵", (0.09, -0.03, -0.09), True, "head"),
    ("右耳", (0.09, -0.03, -0.09), False, "head"),
    ("左耳", (-0.09, -0.03, -0.09), False, "head"),
    ("额头前", (0.0, 0.05, 0.15), False, "head"),
    ("头顶上方", (0.0, 0.3, 0.0), False, "head"),
    ("嘴前", (0.0, -0.1, 0.16), False, "head"),
    ("后脑勺", (0.0, 0.0, -0.22), False, "head"),
    ("胸口", (0.0, -0.35, 0.12), False, "body"),
    ("两边肩膀", (0.2, -0.22, -0.04), True, "body"),
    ("背后（两肩上方）", (0.16, -0.18, -0.24), True, "body"),
    ("两边腰间", (0.2, -0.65, 0.02), True, "body"),
)


@dataclass(frozen=True)
class Shortcut:
    id: str
    action: str = "talk"
    gesture: str = "press"
    button: str = "trigger"
    hand: str = "any"
    anchor: str = "head"
    shape: str = "sphere"
    pos: Vec3 = (0.09, -0.03, -0.09)
    size: Vec3 = (0.22, 0.22, 0.22)
    rot: Vec3 = (0.0, 0.0, 0.0)
    mirror: bool = False
    hold_s: float = 0.5
    enabled: bool = True
    distance: float = 0.2
    direction: str = "any"

    @property
    def zoned(self) -> bool:
        """这个手势看不看位置（双手拉开、翻手腕在身前哪儿都行）。"""
        return self.gesture not in ("pull", "flip")

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["pos"], data["size"], data["rot"] = list(self.pos), list(self.size), list(self.rot)
        return data

    def copies(self) -> list[tuple[Vec3, Vec3]]:
        """(中心, 旋转)：左右镜像时多一份对称的。"""
        found = [(self.pos, self.rot)]
        if self.mirror:
            (x, y, z), (rx, ry, rz) = self.pos, self.rot
            found.append(((-x, y, z), (rx, -ry, -rz)))
        return found


def _number(value: Any, low: float, high: float, fallback: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return min(high, max(low, number)) if math.isfinite(number) else fallback


def _vec(value: Any, low: float, high: float, fallback: Vec3) -> Vec3:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return fallback
    x, y, z = (_number(v, low, high, f) for v, f in zip(value, fallback, strict=True))
    return (x, y, z)


def _pick(value: Any, table: tuple[tuple[str, str], ...], fallback: str) -> str:
    return str(value) if any(value == key for key, _label in table) else fallback


def clean(data: Any, index: int = 0) -> Shortcut | None:
    """设置里读出来的一条；认不出功能的丢掉，其余坏值换默认。"""
    if not isinstance(data, dict) or not any(data.get("action") == k for k, _l in ACTIONS):
        return None
    base = Shortcut("")
    action = str(data["action"])
    gesture = _pick(data.get("gesture"), GESTURES, "press")
    if GESTURE_ONLY.get(gesture, action) != action:
        gesture = "press"
    return Shortcut(
        id=str(data.get("id") or f"s{index}"), action=action, gesture=gesture,
        button=_pick(data.get("button"), BUTTONS, "trigger"),
        hand=_pick(data.get("hand"), HANDS, "any"),
        anchor=_pick(data.get("anchor"), ANCHORS, "head"),
        shape=_pick(data.get("shape"), SHAPES, "sphere"),
        pos=_vec(data.get("pos"), -POS_LIMIT, POS_LIMIT, base.pos),
        size=_vec(data.get("size"), SIZE_MIN, SIZE_MAX, base.size),
        rot=_vec(data.get("rot"), -180.0, 180.0, base.rot),
        mirror=bool(data.get("mirror")),
        hold_s=_number(data.get("hold_s"), 0.2, 3.0, TIMED.get(gesture, 0.5)),
        enabled=bool(data.get("enabled", True)),
        distance=_number(data.get("distance"), 0.05, 0.8, DISTANCED.get(gesture, 0.2)),
        direction=_pick(data.get("direction"), DIRECTIONS, "any"))


def clean_list(data: Any) -> list[Shortcut]:
    found: list[Shortcut] = []
    ids: set[str] = set()
    for index, item in enumerate(data if isinstance(data, list) else []):
        shortcut = clean(item, index)
        if shortcut is None:
            continue
        if shortcut.id in ids:              # 撞号了：界面按号找条目
            shortcut = Shortcut(**{**asdict(shortcut), "id": f"{shortcut.id}_{index}"})
        ids.add(shortcut.id)
        found.append(shortcut)
    return found


def defaults(settings: Any = None) -> list[Shortcut]:
    """没在快捷键卡片里动过时的那一套：按旧版几个开关和距离算，老用户升级后行为不变。"""
    def get(name: str, fallback: Any) -> Any:
        return getattr(settings, name, fallback)

    ear, brow = float(get("vr_ear_radius", 0.22)), float(get("vr_ocr_radius", 0.15))
    return [
        Shortcut("talk", "talk", pos=(0.09, -0.03, -0.09), size=(ear, ear, ear), mirror=True,
                 enabled=bool(get("vr_gesture_enabled", True))),
        Shortcut("ocr", "ocr", "long", pos=(0.0, 0.05, 0.15), size=(brow, brow, brow),
                 enabled=bool(get("vr_ocr_enabled", True))),
        Shortcut("pull", "window", "pull", enabled=bool(get("vr_window_pull", True)),
                 distance=DISTANCED["pull"]),
        Shortcut("top", "window", pos=(0.0, 0.3, 0.0), size=(0.2, 0.2, 0.2),
                 enabled=bool(get("vr_window_overhead", False))),
    ]


def resolve(settings: Any) -> list[Shortcut]:
    """现在生效的快捷键。"""
    stored = getattr(settings, "vr_shortcuts", None)
    return defaults(settings) if stored is None else clean_list(stored)


def button_parts(button: str) -> set[str]:
    """这个「按键」实际要按着哪几个。"""
    return {"trigger", "grip"} if button == "trigger_grip" else {button}


# ---------- 几何 ----------
def capsule_half(size: Vec3) -> float:
    """胶囊中间那段直筒的半长（沿自己的 Y 轴；总半高 = 大小的 Y）。"""
    return max(0.0, size[1] - size[0])


def _inside(shape: str, local: list[float], size: Vec3) -> float:
    if shape == "capsule":          # 半径取宽；深和宽不一样时横截面是椭圆
        over = max(0.0, abs(local[1]) - capsule_half(size))
        return math.hypot(local[0], local[2] * size[0] / size[2], over) / min(size[0], size[1])
    scaled = [abs(local[i]) / size[i] for i in range(3)]
    return max(scaled) if shape == "box" else math.hypot(*scaled)
def rotation(rot: Vec3) -> Mat3:
    """Unity 的欧拉角 → 旋转矩阵 R = Ry · Rx · Rz。"""
    rx, ry, rz = (math.radians(a) for a in rot)
    cx, sx, cy, sy, cz, sz = (math.cos(rx), math.sin(rx), math.cos(ry), math.sin(ry),
                              math.cos(rz), math.sin(rz))
    return ((cy * cz + sy * sx * sz, -cy * sz + sy * sx * cz, sy * cx),
            (cx * sz, cx * cz, -sx),
            (-sy * cz + cy * sx * sz, sy * sz + cy * sx * cz, cy * cx))


def ratio(shortcut: Shortcut, point: Vec3, copy: int | None = None) -> float:
    """点在判定区里的位置：0 是正中，1 是边上，>1 在外面。`point` 是 Unity 式本地坐标。"""
    best = math.inf
    for number, (pos, rot) in enumerate(shortcut.copies()):
        if copy is not None and number != copy:
            continue
        matrix = rotation(rot)
        delta = [point[i] - pos[i] for i in range(3)]
        local = [sum(matrix[r][c] * delta[r] for r in range(3)) for c in range(3)]   # 转置
        best = min(best, _inside(shortcut.shape, local, shortcut.size))
    return best


def frame(hmd: Matrix34, anchor: str) -> tuple[Mat3, Vec3]:
    """判定区挂在哪个坐标系上：(旋转, 原点)。跟身体的只取水平朝向。"""
    origin = (hmd[0][3], hmd[1][3], hmd[2][3])
    if anchor != "body":
        return ((hmd[0][0], hmd[0][1], hmd[0][2]), (hmd[1][0], hmd[1][1], hmd[1][2]),
                (hmd[2][0], hmd[2][1], hmd[2][2])), origin
    # 右手方向抬头低头都是水平的，只有歪头会偏一点，投到水平面上就行
    x, z = hmd[0][0], hmd[2][0]
    length = math.hypot(x, z)
    if length < 1e-6:
        x, z, length = 1.0, 0.0, 1.0
    x, z = x / length, z / length
    return ((x, 0.0, -z), (0.0, 1.0, 0.0), (z, 0.0, x)), origin


def local_point(hmd: Matrix34, world: Sequence[float], anchor: str = "head") -> Vec3:
    """世界坐标 → Unity 式本地坐标。"""
    matrix, origin = frame(hmd, anchor)
    delta = [world[i] - origin[i] for i in range(3)]
    x, y, z = (sum(matrix[r][c] * delta[r] for r in range(3)) for c in range(3))
    return (x, y, -z)


def world_point(hmd: Matrix34, local: Sequence[float], anchor: str = "head") -> Vec3:
    """Unity 式本地坐标 → 世界坐标。"""
    matrix, origin = frame(hmd, anchor)
    point = (local[0], local[1], -local[2])
    x, y, z = (sum(matrix[r][c] * point[c] for c in range(3)) + origin[r] for r in range(3))
    return (x, y, z)


def centers(hmd: Matrix34, shortcut: Shortcut) -> list[Vec3]:
    """判定区中心的世界坐标（镜像的有两个）。"""
    return [world_point(hmd, pos, shortcut.anchor) for pos, _rot in shortcut.copies()]


def conflicts(shortcuts: Sequence[Shortcut]) -> list[tuple[str, str]]:
    """同一个地方、同一只手、同一个按键、同一种手势绑了两件事的 (id, id)。"""
    found = []
    live = [s for s in shortcuts if s.enabled]
    for i, a in enumerate(live):
        for b in live[i + 1:]:
            if a.gesture != b.gesture or (a.button != b.button and a.gesture not in NO_BUTTON):
                continue
            if "any" not in (a.hand, b.hand) and a.hand != b.hand:
                continue
            if a.gesture not in ("pull", "flip") and not any(
                    math.dist(pa, pb) < 0.08 for pa, _r in a.copies() for pb, _r in b.copies()):
                continue
            found.append((a.id, b.id))
    return found
