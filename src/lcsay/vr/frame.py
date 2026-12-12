"""把「抓图那一刻左眼看到的画面」摆回空间里：纯几何，不碰 OpenVR。

抓图时记下左眼的位姿和投影正切。在眼前 `distance` 米处立一块与眼睛同朝向的板，
板的上下左右正好卡在视锥上，那么板上第 (u, v) 处的像素就盖在当时那个方向的物体上。
之后转头，板不动——译文就留在原文那里。

约定：OpenVR 的 3x4 矩阵（行主序，最后一列是平移），米；眼睛本地系 -z 是前方。
投影正切按 `GetProjectionRaw`：左为负、右为正；上为负、下为正（图像 v 向下）。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

Matrix34 = Sequence[Sequence[float]]
Vec3 = tuple[float, float, float]

#: 板立在眼前多远（米）。只影响视差：越远越贴近远处的招牌，太近会挡手
DISTANCE_M = 1.5
#: 墙面最远认到多远、最斜认到多斜；超出就当认错了
FARTHEST_M = 60.0
STEEPEST_DEG = 70.0


def compose(a: Matrix34, b: Matrix34) -> list[list[float]]:
    """a · b（都是 3x4 刚体变换）。"""
    rows = []
    for r in range(3):
        row = [sum(a[r][k] * b[k][c] for k in range(3)) for c in range(3)]
        row.append(sum(a[r][k] * b[k][3] for k in range(3)) + a[r][3])
        rows.append(row)
    return rows


def _column(m: Matrix34, c: int) -> Vec3:
    return float(m[0][c]), float(m[1][c]), float(m[2][c])


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


@dataclass(frozen=True)
class EyeShot:
    """一次抓图的几何：左眼世界位姿 + 投影正切。"""

    eye: tuple[tuple[float, ...], ...]          # 3x4
    left: float
    right: float
    top: float
    bottom: float

    @classmethod
    def from_poses(cls, hmd: Matrix34, eye_to_head: Matrix34,
                   tangents: Sequence[float]) -> EyeShot:
        eye = compose(hmd, eye_to_head)
        left, right, top, bottom = (float(t) for t in tangents)
        return cls(tuple(tuple(row) for row in eye), left, right, top, bottom)

    @property
    def aspect(self) -> float:
        """视锥的宽高比（真实的，不是纹理的）。"""
        return (self.right - self.left) / max(1e-6, self.bottom - self.top)

    def panel(self, u0: float = 0.0, v0: float = 0.0, u1: float = 1.0, v1: float = 1.0,
              distance: float = DISTANCE_M) -> Panel:
        """画面里 (u0,v0)-(u1,v1) 这一块（0..1，原点左上）对应的板。"""
        span_x, span_y = self.right - self.left, self.bottom - self.top
        cx = self.left + (u0 + u1) / 2 * span_x
        cy = -(self.top + (v0 + v1) / 2 * span_y)       # 换成「向上为正」
        width = distance * (u1 - u0) * span_x
        height = distance * (v1 - v0) * span_y
        offset = (cx * distance, cy * distance, -distance)
        eye = self.eye
        center = tuple(
            sum(eye[r][k] * offset[k] for k in range(3)) + eye[r][3] for r in range(3))
        matrix = [[eye[r][0], eye[r][1], eye[r][2], center[r]] for r in range(3)]
        return Panel(matrix, width, height)


@dataclass(frozen=True)
class Panel:
    """空间里的一块板：`matrix` 是板中心的位姿（板面朝 +z），宽高单位米。"""

    matrix: list[list[float]]
    width: float
    height: float

    def hit(self, origin: Sequence[float],
            direction: Sequence[float]) -> tuple[float, float] | None:
        """射线打在板上的 (u, v)（0..1，原点左上）；打不中返回 None。"""
        normal = _column(self.matrix, 2)
        center = _column(self.matrix, 3)
        facing = _dot(direction, normal)
        if abs(facing) < 1e-6:
            return None
        t = _dot([center[i] - origin[i] for i in range(3)], normal) / facing
        if t <= 0:
            return None
        point = [origin[i] + t * direction[i] - center[i] for i in range(3)]
        u = _dot(point, _column(self.matrix, 0)) / self.width + 0.5
        v = 0.5 - _dot(point, _column(self.matrix, 1)) / self.height
        if not (0.0 <= u <= 1.0 and 0.0 <= v <= 1.0):
            return None
        return u, v


def pitched(hand: Matrix34, tilt_deg: float) -> list[list[float]]:
    """绕自身 x 轴低头 `tilt_deg` 度，位置不变。"""
    a = math.radians(tilt_deg)
    c, s = math.cos(a), math.sin(a)
    return compose(hand, [[1.0, 0.0, 0.0, 0.0], [0.0, c, s, 0.0], [0.0, -s, c, 0.0]])


def trimmed(aim: Matrix34, up_deg: float, right_deg: float) -> list[list[float]]:
    """射线微调：绕自身轴抬头 `up_deg` 度、往右偏 `right_deg` 度，位置不变。"""
    a = math.radians(-right_deg)
    c, s = math.cos(a), math.sin(a)
    turned = compose(aim, [[c, 0.0, s, 0.0], [0.0, 1.0, 0.0, 0.0], [-s, 0.0, c, 0.0]])
    return pitched(turned, -up_deg)


def level(m: Matrix34) -> list[list[float]]:
    """把板的横轴放平（只去掉左右歪斜，朝向和位置不变）。板面朝正上 / 正下时原样返回。"""
    z = _column(m, 2)
    x = (z[2], 0.0, -z[0])                      # 上 × z
    size = math.sqrt(_dot(x, x))
    if size < 0.2:
        return [[float(v) for v in row] for row in m]
    x = (x[0] / size, 0.0, x[2] / size)
    y = (z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0])
    return [[x[r], y[r], z[r], float(m[r][3])] for r in range(3)]


def pointer_ray(aim: Matrix34) -> tuple[Vec3, Vec3]:
    """`aim`（指尖姿态）指出去的射线：起点，单位方向（它的 -z）。"""
    origin = _column(aim, 3)
    direction = tuple(-float(aim[r][2]) for r in range(3))
    length = math.sqrt(_dot(direction, direction)) or 1.0
    return origin, (direction[0] / length, direction[1] / length, direction[2] / length)


def eye_half(width: int, height: int, aspect: float) -> bool:
    """镜像纹理是不是左右两眼拼在一起的：宽高比远大于单眼视锥就是。"""
    return height > 0 and width / height > aspect * 1.5


def in_front(hmd: Matrix34, distance: float, drop: float = 0.0) -> list[list[float]]:
    """视线正前方 `distance` 米、低 `drop` 米处一块竖直的板，面朝人（只跟偏航，不跟低头歪头）。"""
    fx, fz = -float(hmd[0][2]), -float(hmd[2][2])
    length = math.hypot(fx, fz)
    if length < 1e-6:                           # 正对天 / 地：随便给个朝向
        fx, fz, length = 0.0, -1.0, 1.0
    fx, fz = fx / length, fz / length
    # 板的 +z 朝向人（= -前方），+y 朝上，+x = y × z
    z = (-fx, 0.0, -fz)
    x = (z[2], 0.0, -z[0])
    head = _column(hmd, 3)
    center = (head[0] + fx * distance, head[1] - drop, head[2] + fz * distance)
    return [[x[0], 0.0, z[0], center[0]],
            [x[1], 1.0, z[1], center[1]],
            [x[2], 0.0, z[2], center[2]]]


def on_wrist(tilt_deg: float = -60.0, back: float = 0.1, up: float = 0.05) -> list[list[float]]:
    """挂在手柄上的板：往手腕方向退 `back` 米、往上 `up` 米，绕 x 轴转到朝向脸。"""
    a = math.radians(tilt_deg)
    c, s = math.cos(a), math.sin(a)
    return [[1.0, 0.0, 0.0, 0.0],
            [0.0, c, -s, up],
            [0.0, s, c, back]]


def offset(x: float = 0.0, y: float = 0.0, z: float = 0.0) -> list[list[float]]:
    """只平移、不转的 3x4。"""
    return [[1.0, 0.0, 0.0, x], [0.0, 1.0, 0.0, y], [0.0, 0.0, 1.0, z]]


def invert(m: Matrix34) -> list[list[float]]:
    """刚体变换的逆：旋转转置，平移跟着转回去。"""
    return [[float(m[0][r]), float(m[1][r]), float(m[2][r]),
             -sum(m[k][r] * m[k][3] for k in range(3))] for r in range(3)]


def yaw_of(hmd: Matrix34) -> float:
    """头朝水平哪个方向（弧度，右转为正）；低头抬头、歪头不影响。"""
    return math.atan2(-float(hmd[0][2]), float(hmd[2][2]))


def yaw_frame(position: Sequence[float], yaw: float) -> list[list[float]]:
    """立在 `position`、只带偏航的坐标系：-z 是 `yaw` 指的前方，+y 永远朝上。"""
    c, s = math.cos(yaw), math.sin(yaw)
    return [[c, 0.0, -s, float(position[0])],
            [0.0, 1.0, 0.0, float(position[1])],
            [s, 0.0, c, float(position[2])]]


def project(shot: EyeShot, head: Sequence[float], point: Sequence[float]) -> tuple[float, float]:
    """空间里的一点落在画面的哪里（u, v）。

    方向从两眼中间的 `head` 看过去：人用两只眼对准选框，取中间最接近他框的东西。
    """
    d = [point[i] - head[i] for i in range(3)]
    x, y, z = (_dot(d, _column(shot.eye, c)) for c in range(3))
    depth = max(1e-6, -z)
    u = (x / depth - shot.left) / (shot.right - shot.left)
    v = (-y / depth - shot.top) / (shot.bottom - shot.top)
    return u, v


def surface_panel(shot: EyeShot, plane: tuple[float, float, float],
                  corners: Sequence[tuple[float, float]]
                  ) -> tuple[Panel, list[tuple[float, float]]] | None:
    """画面里四个角 (u, v) 打在平面 `1/z = a·tx + b·ty + c` 上，给出贴住它的板。

    返回板和四个角在板上的 (u, v)；平面在某个角上跑到身后或太斜时返回 None。
    """
    a, b, c = plane
    points = []
    for u, v in corners:
        tx = shot.left + u * (shot.right - shot.left)
        ty = -(shot.top + v * (shot.bottom - shot.top))
        inv = a * tx + b * ty + c
        if inv < 1 / FARTHEST_M:
            return None
        points.append((tx / inv, ty / inv, -1 / inv))          # 眼睛本地系
    length = math.sqrt(a * a + b * b + c * c)
    if length < 1e-9 or c / length < math.cos(math.radians(STEEPEST_DEG)):
        return None
    normal = (-a / length, -b / length, c / length)            # 朝向人
    up = (shot.eye[1][0], shot.eye[1][1], shot.eye[1][2])     # 房间的「上」换到眼睛本地系
    x = (up[1] * normal[2] - up[2] * normal[1], up[2] * normal[0] - up[0] * normal[2],
         up[0] * normal[1] - up[1] * normal[0])
    if _dot(x, x) < 0.04:                       # 看的是地面或天花板：跟画面的横向走
        x = (1 - normal[0] ** 2, -normal[0] * normal[1], -normal[0] * normal[2])
    size = math.sqrt(_dot(x, x))
    x = (x[0] / size, x[1] / size, x[2] / size)
    y = (normal[1] * x[2] - normal[2] * x[1], normal[2] * x[0] - normal[0] * x[2],
         normal[0] * x[1] - normal[1] * x[0])
    origin = points[0]
    flat = [(_dot([p[i] - origin[i] for i in range(3)], x),
             _dot([p[i] - origin[i] for i in range(3)], y)) for p in points]
    low_s, high_s = min(s for s, _ in flat), max(s for s, _ in flat)
    low_t, high_t = min(t for _, t in flat), max(t for _, t in flat)
    width, height = high_s - low_s, high_t - low_t
    if width < 1e-4 or height < 1e-4:
        return None
    center = [origin[i] + x[i] * (low_s + high_s) / 2 + y[i] * (low_t + high_t) / 2
              for i in range(3)]
    local = [[x[r], y[r], normal[r], center[r]] for r in range(3)]
    uv = [((s - low_s) / width, (high_t - t) / height) for s, t in flat]
    return Panel(compose(shot.eye, local), width, height), uv


def facing(head: Sequence[float], point: Sequence[float]) -> list[list[float]]:
    """立在 `point`、面朝 `head` 的板的位姿（横轴保持水平）。"""
    z = [head[i] - point[i] for i in range(3)]
    size = math.sqrt(_dot(z, z)) or 1.0
    z = [v / size for v in z]
    x = [z[2], 0.0, -z[0]]                      # 上 × z
    size = math.sqrt(_dot(x, x))
    x = [v / size for v in x] if size > 1e-6 else [1.0, 0.0, 0.0]
    y = (z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0])
    return [[x[r], y[r], z[r], float(point[r])] for r in range(3)]
