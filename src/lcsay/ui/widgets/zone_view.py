"""VR 快捷键的三维视图：一个戴着头显的小人，判定区画在它身上，拖 Unity 式的手柄来调。

用 QPainter 软件画（不上 OpenGL）：主窗口投进 VR 时是整窗渲成图片的，显卡直绘的控件
画不进去。坐标和 `vr.shortcuts` 一样：米，x 右、y 上、z 前，原点在两眼之间。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Sequence
from dataclasses import replace

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QHelpEvent,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPen,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import QButtonGroup, QToolButton, QToolTip, QWidget

from ...i18n import tr
from ...vr import shortcuts
from ...vr.shortcuts import Shortcut, Vec3
from .. import icons
from .controls import HelpDot
from .shortcut_row import INK, color_of, ranks

#: Unity 的坐标轴配色
AXIS_COLORS = (QColor("#db3e1d"), QColor("#9af348"), QColor("#3a7af8"))
ACTIVE = QColor("#f6f232")          # 正在拖 / 指着的那一根
AXIS_NAMES = ("X", "Y", "Z")
MOVE, ROTATE, SCALE = "move", "rotate", "scale"

HANDLE_PX = 78                      # 手柄在屏幕上的长度，远近都一样
GRAB_PX = 9
FOV = math.radians(36)
FLOOR = -1.62
#: 视角：(水平转角, 俯仰)，度
VIEWS = {"free": (148.0, 12.0), "back": (0.0, 8.0), "front": (180.0, 8.0),
         "right": (90.0, 8.0), "left": (-90.0, 8.0), "top": (0.0, 89.0), "bottom": (0.0, -89.0)}
VIEW_NAMES = {"back": "从背后", "front": "正面", "right": "右侧",
              "left": "左侧", "top": "俯视", "bottom": "仰视"}
#: 右上角坐标架上的六个锥：(方向, 点了切到哪个视角, 哪根轴, 正向)
CONES = tuple((tuple(sign if i == axis else 0.0 for i in range(3)), view, axis, sign > 0)
              for axis, sign, view in ((0, 1.0, "right"), (0, -1.0, "left"), (1, 1.0, "top"),
                                       (1, -1.0, "bottom"), (2, 1.0, "front"), (2, -1.0, "back")))
CONE_LEN = 30                       # 坐标架的半径（像素）
COMPASS_INSET = 84                  # 坐标架中心离右边、上边多远
TOOL_TIPS = ((MOVE, "移动（W）"), (ROTATE, "旋转（E）"), (SCALE, "缩放（R）"))
HINT = "拖箭头移动、拖圆环旋转、拖方块缩放（按住 Ctrl 对齐网格）；空白处拖动转视角，点一下视图后能用滚轮缩放，W / E / R 切换工具。"  # noqa: E501


def add(a: Sequence[float], b: Sequence[float]) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a: Sequence[float], b: Sequence[float]) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def mul(a: Sequence[float], k: float) -> Vec3:
    return (a[0] * k, a[1] * k, a[2] * k)


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Sequence[float], b: Sequence[float]) -> Vec3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def unit(a: Sequence[float]) -> Vec3:
    length = math.sqrt(dot(a, a))
    return mul(a, 1.0 / length) if length > 1e-9 else (0.0, 0.0, 0.0)


def apply(matrix: shortcuts.Mat3, v: Sequence[float]) -> Vec3:
    return (dot(matrix[0], v), dot(matrix[1], v), dot(matrix[2], v))


def wrap(angle: float) -> float:
    return (angle + 180.0) % 360.0 - 180.0


# ---------- 小人 ----------
Face = tuple[tuple[Vec3, ...], QColor]


def _ellipsoid(center: Vec3, radii: Vec3, color: str, rings: int = 10,
               sides: int = 14) -> list[Face]:
    def point(i: int, j: int) -> Vec3:
        lat, lon = math.pi * i / rings - math.pi / 2, 2 * math.pi * j / sides
        return add(center, (radii[0] * math.cos(lat) * math.sin(lon), radii[1] * math.sin(lat),
                            radii[2] * math.cos(lat) * math.cos(lon)))

    tone = QColor(color)
    return [((point(i, j), point(i, j + 1), point(i + 1, j + 1), point(i + 1, j)), tone)
            for i in range(rings) for j in range(sides)]


def _limb(a: Vec3, b: Vec3, ra: float, rb: float, color: str, sides: int = 8,
          flat: float = 1.0) -> list[Face]:
    """从 a 到 b 的一截圆台；`flat` 是前后方向压扁的比例（躯干用）。"""
    axis = unit(sub(b, a))
    side = unit(cross(axis, (0.0, 0.0, 1.0) if abs(axis[2]) < 0.9 else (1.0, 0.0, 0.0)))
    front = cross(side, axis)

    def ring(center: Vec3, radius: float, j: int) -> Vec3:
        angle = 2 * math.pi * j / sides
        return add(center, add(mul(side, radius * math.cos(angle)),
                               mul(front, radius * flat * math.sin(angle))))

    tone = QColor(color)
    return [((ring(a, ra, j), ring(a, ra, j + 1), ring(b, rb, j + 1), ring(b, rb, j)), tone)
            for j in range(sides)]


def _box(center: Vec3, size: Vec3, color: str) -> list[Face]:
    hx, hy, hz = (s / 2 for s in size)
    p = [add(center, (x * hx, y * hy, z * hz)) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
    order = ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))
    tone = QColor(color)
    return [(tuple(p[i] for i in quad), tone) for quad in order]


def mannequin() -> list[Face]:
    """戴头显的人：头（含鼻子、耳朵）、头显和绑带、身体、四肢。"""
    skin, shirt, pants, shell, lens = "#d9b39a", "#5b6b85", "#3f4654", "#eef0f4", "#1d222b"
    faces: list[Face] = []
    faces += _ellipsoid((0.0, -0.025, -0.085), (0.088, 0.118, 0.1), skin, 12, 18)     # 头
    faces += _limb((0.0, -0.035, 0.012), (0.0, -0.062, 0.033), 0.006, 0.014, skin, 6)  # 鼻
    faces += _box((0.0, -0.095, 0.006), (0.038, 0.008, 0.012), "#a9695f")             # 嘴
    for side in (-1.0, 1.0):
        faces += _ellipsoid((0.09 * side, -0.03, -0.09), (0.013, 0.032, 0.022), skin, 6, 10)  # 耳
        faces += _box((0.091 * side, 0.004, -0.045), (0.008, 0.022, 0.1), lens)        # 侧绑带
    faces += _box((0.0, 0.002, 0.038), (0.168, 0.078, 0.058), shell)                  # 头显
    faces += _box((0.0, 0.002, 0.071), (0.15, 0.058, 0.008), lens)
    faces += _box((0.0, 0.004, -0.186), (0.11, 0.04, 0.012), lens)                    # 后绑带
    faces += _box((0.0, 0.094, -0.08), (0.026, 0.01, 0.17), lens)                     # 顶绑带
    faces += _limb((0.0, -0.11, -0.09), (0.0, -0.21, -0.09), 0.042, 0.048, skin)      # 脖子
    faces += _limb((0.0, -0.2, -0.09), (0.0, -0.48, -0.09), 0.17, 0.13, shirt, 12, 0.62)
    faces += _limb((0.0, -0.48, -0.09), (0.0, -0.7, -0.09), 0.13, 0.15, shirt, 12, 0.66)
    faces += _ellipsoid((0.0, -0.2, -0.09), (0.175, 0.04, 0.1), shirt, 6, 12)
    for side in (-1.0, 1.0):
        faces += _ellipsoid((0.19 * side, -0.23, -0.09), (0.052, 0.05, 0.052), shirt, 6, 10)
        faces += _limb((0.205 * side, -0.24, -0.09), (0.25 * side, -0.52, -0.1),
                       0.045, 0.033, shirt)
        faces += _limb((0.25 * side, -0.52, -0.1), (0.265 * side, -0.76, -0.03), 0.033, 0.025, skin)
        faces += _ellipsoid((0.268 * side, -0.82, -0.015), (0.025, 0.055, 0.032), skin, 6, 8)
        faces += _limb((0.085 * side, -0.68, -0.09), (0.1 * side, -1.13, -0.08),
                       0.075, 0.048, pants)
        faces += _limb((0.1 * side, -1.13, -0.08), (0.11 * side, -1.57, -0.1), 0.048, 0.036, pants)
        faces += _box((0.11 * side, -1.59, -0.055), (0.085, 0.05, 0.19), lens)
    return faces


class ZoneView(QWidget):
    """`picked(id)`：点中了某个判定区；`edited(Shortcut)`：拖手柄改了（拖动中一直发）；
    `committed()`：松手。"""

    picked = Signal(str)
    edited = Signal(object)
    committed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(440)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setProperty("ownDrag", True)       # VR 里按住拖是拖手柄，不是滚页面
        self.items: list[Shortcut] = []
        self.selected = ""
        self.tool = MOVE
        self.labels: Callable[[Shortcut], str] = lambda s: s.action
        #: 实时手柄位置（相对头的坐标）；没连 VR 是空的
        self.hands: dict[str, Vec3] = {}
        self.yaw, self.pitch = VIEWS["free"]
        self.distance = 1.6
        self.target: Vec3 = (0.0, -0.15, -0.03)
        self._mesh = mannequin()
        self._hover: int | None = None          # 指着的手柄轴；3 = 中心
        self._drag: dict | None = None
        self.view_name = "free"
        self.ortho = False                      # 正交投影（没有近大远小）
        self._overlay()

    def _overlay(self) -> None:
        """画面里的图标：左上角切工具，左下角一个问号说怎么操作。"""
        self.tool_buttons: dict[str, QToolButton] = {}
        group = QButtonGroup(self)
        for row, (tool, tip) in enumerate(TOOL_TIPS):
            button = QToolButton(self)
            button.setCheckable(True)
            button.setChecked(tool == self.tool)
            button.setIcon(icons.icon(tool, "#f2f4f8", 18))
            button.setIconSize(QSize(18, 18))
            button.setToolTip(tr(tip))
            button.setAccessibleName(tr(tip))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet(
                "QToolButton { background: rgba(20, 22, 26, 170); border: 0; border-radius: 6px;"
                " padding: 0; min-height: 0; }"
                "QToolButton:hover { background: rgba(70, 76, 86, 220); }"
                "QToolButton:checked { background: #3b6fd0; }")
            button.setFixedSize(32, 32)
            button.move(10, 10 + row * 36)
            button.clicked.connect(lambda _c=False, t=tool: self.set_tool(t))
            group.addButton(button)
            self.tool_buttons[tool] = button
        self.help = HelpDot(HINT, self)

    def resizeEvent(self, event) -> None:
        self.help.move(10, self.height() - self.help.height() - 10)
        super().resizeEvent(event)

    def sizeHint(self) -> QSize:
        return QSize(640, 460)

    # ---------- 外面来的 ----------
    def show_items(self, items: Sequence[Shortcut], selected: str) -> None:
        self.items, self.selected = list(items), selected
        self.update()

    def set_tool(self, tool: str) -> None:
        self.tool = tool
        self.tool_buttons[tool].setChecked(True)
        self._hover = None
        self.update()

    def set_view(self, name: str) -> None:
        self.yaw, self.pitch = VIEWS[name]
        self.view_name = name
        if name == "free":
            self.distance, self.target = 1.6, (0.0, -0.15, -0.03)
        self.update()

    def current(self) -> Shortcut | None:
        return next((s for s in self.items if s.id == self.selected and s.zoned), None)

    # ---------- 相机 ----------
    def basis(self) -> tuple[Vec3, Vec3, Vec3]:
        """(右, 上, 前)。水平转角 0 = 从背后看过去。"""
        yaw, pitch = math.radians(self.yaw), math.radians(self.pitch)
        forward = (-math.sin(yaw) * math.cos(pitch), -math.sin(pitch),
                   math.cos(yaw) * math.cos(pitch))
        right = (math.cos(yaw), 0.0, math.sin(yaw))
        return right, cross(forward, right), forward

    def eye(self) -> Vec3:
        return sub(self.target, mul(self.basis()[2], self.distance))

    def focal(self) -> float:
        return max(1.0, min(self.height(), self.width() * 0.8)) / 2 / math.tan(FOV / 2)

    def view_coords(self, point: Sequence[float]) -> Vec3:
        delta = sub(point, self.eye())
        right, up, forward = self.basis()
        return (dot(delta, right), dot(delta, up), dot(delta, forward))

    def view_depth(self, point: Sequence[float]) -> float:
        """投影时除的那个深度：正交时到处都按注视点算。"""
        return self.distance if self.ortho else max(0.05, self.view_coords(point)[2])

    def toggle_projection(self) -> None:
        self.ortho = not self.ortho
        self.update()

    def project(self, point: Sequence[float]) -> QPointF:
        x, y, _z = self.view_coords(point)
        z = self.view_depth(point)
        focal = self.focal()
        return QPointF(self.width() / 2 + x / z * focal, self.height() / 2 - y / z * focal)

    def _meters(self, pixels: float, at: Sequence[float]) -> float:
        """屏幕上这么多像素，在 `at` 那个深度上是多长。"""
        return pixels * self.view_depth(at) / self.focal()

    # ---------- 手柄的几何 ----------
    def axes(self, item: Shortcut) -> list[Vec3]:
        """三根轴的方向。移动用世界轴；缩放用判定区自己的轴；旋转是欧拉角各自的转轴。"""
        if self.tool == MOVE:
            return [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]
        if self.tool == SCALE:
            matrix = shortcuts.rotation(item.rot)
            return [(matrix[0][i], matrix[1][i], matrix[2][i]) for i in range(3)]
        rx, ry, _rz = item.rot
        yaw = shortcuts.rotation((0.0, ry, 0.0))
        tilt = shortcuts.rotation((rx, ry, 0.0))
        return [apply(yaw, (1.0, 0.0, 0.0)), (0.0, 1.0, 0.0), apply(tilt, (0.0, 0.0, 1.0))]

    def ring(self, center: Vec3, axis: Vec3, radius: float, steps: int = 48) -> list[Vec3]:
        side = unit(cross(axis, (0.0, 1.0, 0.0) if abs(axis[1]) < 0.9 else (1.0, 0.0, 0.0)))
        other = cross(axis, side)
        return [add(center, add(mul(side, radius * math.cos(2 * math.pi * i / steps)),
                                mul(other, radius * math.sin(2 * math.pi * i / steps))))
                for i in range(steps + 1)]

    def handle_at(self, point: QPointF) -> int | None:
        """指针指着哪根轴（3 = 中间那个方块）；没指着返回 None。"""
        item = self.current()
        if item is None:
            return None
        center = item.pos
        origin = self.project(center)
        if self.tool != ROTATE and math.hypot(point.x() - origin.x(),
                                               point.y() - origin.y()) <= GRAB_PX:
            return 3
        length = self._meters(HANDLE_PX, center)
        best: tuple[float, int] | None = None
        for index, axis in enumerate(self.axes(item)):
            if self.tool == ROTATE:
                path = [self.project(p) for p in self.ring(center, axis, length)]
            else:
                path = [origin, self.project(add(center, mul(axis, length)))]
            distance = min(_segment_distance(point, a, b)
                           for a, b in itertools.pairwise(path))
            if distance <= GRAB_PX and (best is None or distance < best[0]):
                best = (distance, index)
        return None if best is None else best[1]

    def zone_at(self, point: QPointF) -> str:
        """点中了哪个判定区（按屏幕上离中心多远）。"""
        found: list[tuple[float, str]] = []
        for item in self.items:
            if not item.zoned:
                continue
            for pos, _rot in item.copies():
                center = self.project(pos)
                radius = max(item.size) / self.view_depth(pos) * self.focal()
                ratio = math.hypot(point.x() - center.x(), point.y() - center.y()) / radius
                if ratio <= 1.0:
                    found.append((ratio, item.id))
        return min(found)[1] if found else ""

    # ---------- 右上角的坐标架 ----------
    def _compass_center(self) -> QPointF:
        return QPointF(self.width() - COMPASS_INSET, COMPASS_INSET)

    def cone_points(self) -> list[tuple[float, QPointF, str, int, bool]]:
        """(深度, 锥尾的屏幕位置, 视角, 轴, 正向)，远的在前。"""
        right, up, forward = self.basis()
        middle = self._compass_center()
        points = [(dot(way, forward),
                   middle + QPointF(dot(way, right) * CONE_LEN, -dot(way, up) * CONE_LEN),
                   view, axis, positive) for way, view, axis, positive in CONES]
        return sorted(points, key=lambda cone: -cone[0])

    def view_at(self, point: QPointF) -> str:
        """指着坐标架上的哪儿：某个锥 → 那个视角；中间的方块或底下的字 → "projection"。"""
        middle = self._compass_center()
        if math.hypot(point.x() - middle.x(), point.y() - middle.y()) <= 8:
            return "projection"
        if abs(point.x() - middle.x()) <= 36 and 40 <= point.y() - middle.y() <= 60:
            return "projection"
        for _depth, at, view, _axis, _positive in reversed(self.cone_points()):   # 近的优先
            if math.hypot(point.x() - at.x(), point.y() - at.y()) <= 10:
                return view
        return ""

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.ToolTip and isinstance(event, QHelpEvent):
            name = self.view_at(QPointF(event.pos()))
            if name:
                tip = "切换正交 / 透视" if name == "projection" else VIEW_NAMES[name]
                QToolTip.showText(event.globalPos(), tr(tip), self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    # ---------- 鼠标键盘 ----------
    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        point = event.position()
        left = event.button() == Qt.MouseButton.LeftButton
        target = self.view_at(point) if left else ""
        if target == "projection":
            self.toggle_projection()
            return
        if target:
            self.set_view(target)
            return
        axis = self.handle_at(point) if left else None
        if axis is not None:
            item = self.current()
            assert item is not None
            self._drag = {"axis": axis, "from": point, "item": item, "changed": False}
            self._hover = axis
        else:
            hit = self.zone_at(point) if left else ""
            if hit:
                self.picked.emit(hit)
            self._drag = {"axis": None, "from": point, "last": point,
                          "pan": event.button() == Qt.MouseButton.MiddleButton}
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        point = event.position()
        drag = self._drag
        if drag is None:
            hover = self.handle_at(point)
            clickable = hover is not None or bool(self.view_at(point))
            self.setCursor(Qt.CursorShape.PointingHandCursor if clickable
                           else Qt.CursorShape.ArrowCursor)
            if hover != self._hover:
                self._hover = hover
                self.update()
            return
        if drag["axis"] is None:
            dx, dy = point.x() - drag["last"].x(), point.y() - drag["last"].y()
            drag["last"] = point
            if drag["pan"]:
                right, up, _f = self.basis()
                self.target = add(self.target, add(mul(right, -self._meters(dx, self.target)),
                                                   mul(up, self._meters(dy, self.target))))
            else:
                self.yaw = wrap(self.yaw - dx * 0.5)
                self.pitch = max(-89.0, min(89.0, self.pitch + dy * 0.4))
                self.view_name = "free"
            self.update()
            return
        snap = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        item = self.dragged(drag["item"], drag["axis"], drag["from"], point, snap)
        drag["changed"] = True
        self.items = [item if s.id == item.id else s for s in self.items]
        self.update()
        self.edited.emit(item)

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        drag, self._drag = self._drag, None
        if drag is not None and drag["axis"] is not None and drag["changed"]:
            self.committed.emit()
        self.update()

    def dragged(self, start: Shortcut, axis: int, origin: QPointF, point: QPointF,
                snap: bool = False) -> Shortcut:
        """从 `origin` 拖到 `point` 之后这一条变成什么样（相对按下时的样子算）。"""
        dx, dy = point.x() - origin.x(), point.y() - origin.y()
        center = start.pos
        limit = shortcuts.POS_LIMIT

        def step(value: float, grid: float) -> float:
            return round(value / grid) * grid if snap else round(value, 3)

        if self.tool == ROTATE:
            forward = self.basis()[2]
            direction = self.axes(start)[axis]
            side = unit(cross(direction, forward))
            if side == (0.0, 0.0, 0.0):
                side = unit(cross(direction, self.basis()[1]))
            middle = self.project(center)
            radius = self._meters(HANDLE_PX, center)
            a = add(center, mul(side, radius))
            turned = add(center, mul(add(mul(side, math.cos(0.05)),
                                         mul(cross(direction, side), math.sin(0.05))), radius))
            angle = _angle(middle, point) - _angle(middle, origin)
            sense = wrap(_angle(middle, self.project(turned)) - _angle(middle, self.project(a)))
            delta = wrap(angle) if sense >= 0 else -wrap(angle)
            rot = list(start.rot)
            rot[axis] = wrap(step(rot[axis] + delta, 15.0))
            return replace(start, rot=(rot[0], rot[1], rot[2]))
        if axis == 3:
            if self.tool == SCALE:
                factor = max(0.05, 1.0 + (dx - dy) / 150)
                x, y, z = (_size(step(v * factor, 0.05)) for v in start.size)
                return replace(start, size=(x, y, z))
            right, up, _f = self.basis()
            moved = add(center, add(mul(right, self._meters(dx, center)),
                                    mul(up, -self._meters(dy, center))))
            x, y, z = (max(-limit, min(limit, step(v, 0.05))) for v in moved)
            return replace(start, pos=(x, y, z))
        direction = self.axes(start)[axis]
        length = self._meters(HANDLE_PX, center)
        base, end = self.project(center), self.project(add(center, mul(direction, length)))
        ux, uy = end.x() - base.x(), end.y() - base.y()
        square = ux * ux + uy * uy
        if square < 16:                 # 这根轴正对着眼睛：左右拖代替
            ux, uy, square = HANDLE_PX, 0.0, HANDLE_PX * HANDLE_PX
        amount = (dx * ux + dy * uy) / square * length
        if self.tool == SCALE:
            size = list(start.size)
            size[axis] = _size(step(size[axis] + amount, 0.05))
            return replace(start, size=(size[0], size[1], size[2]))
        pos = list(start.pos)
        pos[axis] = max(-limit, min(limit, step(pos[axis] + amount, 0.05)))
        return replace(start, pos=(pos[0], pos[1], pos[2]))

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self.hasFocus():
            event.ignore()              # 没点过它：滚轮还是滚页面
            return
        self.distance = max(0.6, min(5.0, self.distance * 0.999 ** event.angleDelta().y()))
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        tools: dict[int, str] = {Qt.Key.Key_W: MOVE, Qt.Key.Key_E: ROTATE, Qt.Key.Key_R: SCALE}
        tool = tools.get(event.key())
        if tool is None:
            super().keyPressEvent(event)
            return
        self.set_tool(tool)

    # ---------- 画 ----------
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QRectF(self.rect())
        painter.setPen(Qt.PenStyle.NoPen)
        sky = QLinearGradient(0, 0, 0, self.height())
        sky.setColorAt(0.0, QColor("#4a4f58"))
        sky.setColorAt(1.0, QColor("#2b2d31"))
        painter.setBrush(sky)
        painter.drawRoundedRect(clip, 10, 10)
        painter.setClipRect(clip)
        self._paint_floor(painter)
        self._paint_body(painter)
        for item in sorted(self.items, key=lambda s: s.id == self.selected):
            if item.zoned and (item.enabled or item.id == self.selected):
                self._paint_zone(painter, item)
        self._paint_labels(painter)
        self._paint_hands(painter)
        current = self.current()
        if current is not None:
            self._paint_handles(painter, current)
        self._paint_compass(painter)
        if not any(s.id == self.selected and s.zoned for s in self.items):
            note = (tr("这个手势不看位置：在身前任意地方做都行")
                    if any(s.id == self.selected for s in self.items) else "")
            painter.setPen(QColor("#e8eaee"))
            painter.drawText(clip.adjusted(12, 0, -12, -10),
                             Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter, note)
        painter.end()

    def _line(self, painter: QPainter, a: Vec3, b: Vec3) -> None:
        if self.view_coords(a)[2] > 0.1 and self.view_coords(b)[2] > 0.1:
            painter.drawLine(self.project(a), self.project(b))

    def _paint_floor(self, painter: QPainter) -> None:
        for i in range(-8, 9):
            v = i * 0.25
            painter.setPen(QPen(QColor(255, 255, 255, 55 if i % 4 == 0 else 24), 1))
            self._line(painter, (v, FLOOR, -2.0), (v, FLOOR, 2.0))
            self._line(painter, (-2.0, FLOOR, v), (2.0, FLOOR, v))
        painter.setPen(QPen(QColor(AXIS_COLORS[2]), 2))     # 脚下指向正前方的箭头
        self._line(painter, (0.0, FLOOR, 0.15), (0.0, FLOOR, 0.6))
        self._line(painter, (0.0, FLOOR, 0.6), (-0.06, FLOOR, 0.5))
        self._line(painter, (0.0, FLOOR, 0.6), (0.06, FLOOR, 0.5))

    def _paint_body(self, painter: QPainter) -> None:
        right, up, forward = self.basis()
        light = unit(add(mul(forward, -1.0), add(mul(up, 0.7), mul(right, 0.35))))
        eye = self.eye()
        drawn = []
        for points, color in self._mesh:
            views = [self.view_coords(p) for p in points]
            if min(v[2] for v in views) <= 0.1:
                continue
            normal = unit(cross(sub(points[1], points[0]), sub(points[2], points[0])))
            if normal == (0.0, 0.0, 0.0):
                normal = unit(cross(sub(points[2], points[0]), sub(points[3], points[0])))
            middle = mul(add(add(points[0], points[1]), add(points[2], points[3])), 0.25)
            towards = mul(forward, -1.0) if self.ortho else sub(eye, middle)
            if dot(normal, towards) < 0:                    # 法线朝向看的人
                normal = mul(normal, -1.0)
            shade = 0.5 + 0.55 * max(0.0, dot(normal, light))
            tone = QColor(*(min(255, int(c * shade)) for c in (color.red(), color.green(),
                                                              color.blue())))
            drawn.append((sum(v[2] for v in views) / 4, tone, points))
        for _depth, tone, points in sorted(drawn, key=lambda face: -face[0]):
            painter.setPen(QPen(tone, 0.7))                 # 同色描边：盖住面之间的缝
            painter.setBrush(tone)
            painter.drawPolygon(QPolygonF([self.project(p) for p in points]))

    def _outline(self, item: Shortcut, pos: Vec3, rot: Vec3) -> list[list[Vec3]]:
        matrix = shortcuts.rotation(rot)
        sx, sy, sz = item.size

        def place(x: float, y: float, z: float) -> Vec3:
            return add(pos, apply(matrix, (x * sx, y * sy, z * sz)))

        if item.shape == "capsule":
            radius, half = min(sx, sy), shortcuts.capsule_half(item.size)

            def point(x: float, y: float, z: float) -> Vec3:
                return add(pos, apply(matrix, (x, y, z)))

            turns = [2 * math.pi * i / 40 for i in range(41)]
            arc = [math.pi * i / 20 for i in range(21)]
            paths = [[point(radius * math.cos(t), end, sz * radius / sx * math.sin(t))
                      for t in turns] for end in (-half, half)]
            for squeeze, flip in ((radius, False), (sz * radius / sx, True)):
                outline = ([(squeeze * math.cos(t), half + radius * math.sin(t)) for t in arc]
                           + [(-squeeze * math.cos(t), -half - radius * math.sin(t)) for t in arc])
                outline.append(outline[0])
                paths.append([point(0.0, v, u) if flip else point(u, v, 0.0)
                              for u, v in outline])
            return paths
        if item.shape == "box":
            corners = [(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
            return [[place(*a), place(*b)] for i, a in enumerate(corners) for b in corners[i + 1:]
                    if sum(u != v for u, v in zip(a, b, strict=True)) == 1]
        turns = [2 * math.pi * i / 40 for i in range(41)]
        return [[place(math.cos(t), math.sin(t), 0) for t in turns],
                [place(math.cos(t), 0, math.sin(t)) for t in turns],
                [place(0, math.cos(t), math.sin(t)) for t in turns]]

    def _surface(self, item: Shortcut, pos: Vec3, rot: Vec3,
                 lines: list[list[Vec3]]) -> list[Vec3]:
        """用来描外轮廓的点。椭球光靠三个圈会缺角，得在整个面上取样。"""
        if item.shape != "sphere":
            return [p for path in lines for p in path]
        matrix = shortcuts.rotation(rot)
        sx, sy, sz = item.size
        points = []
        for i in range(-6, 7):
            lat = math.pi / 12 * i
            for j in range(24):
                lon = math.pi / 12 * j
                points.append(add(pos, apply(matrix, (
                    sx * math.cos(lat) * math.cos(lon), sy * math.sin(lat),
                    sz * math.cos(lat) * math.sin(lon)))))
        return points

    def _paint_zone(self, painter: QPainter, item: Shortcut) -> None:
        chosen = item.id == self.selected
        base = color_of(ranks(self.items).get(item.id))
        for number, (pos, rot) in enumerate(item.copies()):
            color = QColor(base)
            color.setAlpha(255 if number == 0 or not chosen else 190)
            lines = self._outline(item, pos, rot)
            hull = QPolygonF(_hull([self.project(p) for p in self._surface(item, pos, rot, lines)]))
            fill = QColor(base)
            fill.setAlpha(40 if chosen else 30)             # 淡淡填一层，看得出体积
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(fill))
            painter.drawPolygon(hull)
            if not chosen:                                  # 没选中的只留一圈轮廓，免得满屏线
                painter.setPen(QPen(color, 1.8))            # 颜色和编号一致，得看得清
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPolygon(hull)
                continue
            pen = QPen(color, 1.6)
            if not item.enabled:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for path in lines:
                painter.drawPolyline(QPolygonF([self.project(p) for p in path]))
    def _paint_labels(self, painter: QPainter) -> None:
        """编号标在判定区上头（和清单对得上），选中的那条连名字一起写；挤在一起的往上错开。"""
        taken: list[QRectF] = []
        numbers = ranks(self.items)
        for item in sorted(self.items, key=lambda s: s.id != self.selected):
            number = numbers.get(item.id)
            chosen = item.id == self.selected
            if not item.zoned or not (chosen or item.enabled):
                continue
            for copy, (pos, _rot) in enumerate(item.copies()):
                named = chosen and copy == 0
                text = self.labels(item) if named else str(number)
                if named and number is not None:
                    text = f"{number}  {text}"
                width = max(18, painter.fontMetrics().horizontalAdvance(text) + 12)
                top = self.project(add(pos, (0.0, item.size[1], 0.0)))
                box = QRectF(max(4.0, min(self.width() - width - 4, top.x() - width / 2)),
                             max(4.0, top.y() - (34 if named else 22)), width, 18)
                while any(box.intersects(other) for other in taken) and box.top() > 4:
                    box.translate(0, -20)
                taken.append(box)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color_of(number))
                painter.drawRoundedRect(box, 9, 9)
                painter.setPen(QColor(INK))
                painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_hands(self, painter: QPainter) -> None:
        current = self.current()
        for hand, point in self.hands.items():
            inside = current is not None and shortcuts.ratio(current, point) <= 1.0
            color = ACTIVE if inside else QColor("#ffffff")
            painter.setPen(QPen(QColor(20, 22, 26), 1.5))
            painter.setBrush(color)
            at = self.project(point)
            painter.drawEllipse(at, 7, 7)
            painter.setPen(color)
            painter.drawText(at + QPointF(10, 4), "L" if hand == "left" else "R")

    def _paint_handles(self, painter: QPainter, item: Shortcut) -> None:
        center = item.pos
        origin = self.project(center)
        length = self._meters(HANDLE_PX, center)
        active = self._drag["axis"] if self._drag is not None else self._hover
        axes = self.axes(item)
        eye = self.eye()
        # 远的先画
        order = sorted(range(3), key=lambda i: -self.view_coords(
            add(center, mul(axes[i], length)))[2])
        for index in order:
            color = ACTIVE if active == index else AXIS_COLORS[index]
            if self.tool == ROTATE:
                ring = self.ring(center, axes[index], length)
                for a, b in itertools.pairwise(ring):
                    faded = QColor(color)
                    if dot(sub(a, center), sub(eye, center)) < 0:   # 背面那半圈淡一些
                        faded.setAlpha(70)
                    painter.setPen(QPen(faded, 2.4))
                    painter.drawLine(self.project(a), self.project(b))
                continue
            tip = self.project(add(center, mul(axes[index], length)))
            painter.setPen(QPen(color, 2.6))
            painter.drawLine(origin, tip)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            ux, uy = tip.x() - origin.x(), tip.y() - origin.y()
            size = math.hypot(ux, uy)
            if self.tool == SCALE:
                painter.drawRect(QRectF(tip.x() - 5.5, tip.y() - 5.5, 11, 11))
            elif size > 4:                                  # 圆锥箭头
                ux, uy = ux / size, uy / size
                painter.drawPolygon(QPolygonF([
                    QPointF(tip.x() + ux * 14, tip.y() + uy * 14),
                    QPointF(tip.x() - uy * 6, tip.y() + ux * 6),
                    QPointF(tip.x() + uy * 6, tip.y() - ux * 6)]))
                painter.drawEllipse(tip, 6 * 0.55, 6 * 0.55)
            else:
                painter.drawEllipse(tip, 6, 6)
            painter.setPen(color)
            if size > 4:
                painter.drawText(QPointF(tip.x() + ux / max(1.0, abs(ux) + abs(uy)) * 24 - 4,
                                         tip.y() + uy / max(1.0, abs(ux) + abs(uy)) * 24 + 4),
                                 AXIS_NAMES[index])
        if self.tool != ROTATE:
            painter.setPen(QPen(QColor(20, 22, 26), 1))
            painter.setBrush(ACTIVE if active == 3 else QColor("#e8eaee"))
            painter.drawRect(QRectF(origin.x() - 5, origin.y() - 5, 10, 10))

    def _paint_compass(self, painter: QPainter) -> None:
        """右上角的坐标架（和 Unity 一样）：点哪个锥就从那一头看，中间回到自由视角。"""
        middle = self._compass_center()
        cones = self.cone_points()

        def cone(at: QPointF, axis: int, positive: bool) -> None:
            color = AXIS_COLORS[axis] if positive else QColor("#b9bec8")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            dx, dy = at.x() - middle.x(), at.y() - middle.y()
            length = math.hypot(dx, dy)
            if length > 10:
                ux, uy = dx / length, dy / length
                painter.drawPolygon(QPolygonF([
                    middle + QPointF(ux * 7, uy * 7),
                    at + QPointF(-uy * 7, ux * 7), at + QPointF(uy * 7, -ux * 7)]))
            painter.drawEllipse(at, 6 if length > 10 else 8, 6 if length > 10 else 8)
            if positive:
                painter.setPen(QColor("#14161a") if length <= 10 else color)
                spot = at if length <= 10 else at + QPointF(dx / length * 13, dy / length * 13)
                painter.drawText(QRectF(spot.x() - 8, spot.y() - 8, 16, 16),
                                 Qt.AlignmentFlag.AlignCenter, AXIS_NAMES[axis])

        for depth, at, _view, axis, positive in cones:
            if depth >= 0:                      # 朝里的画在中心方块后面
                cone(at, axis, positive)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#e8eaee"))
        painter.drawRect(QRectF(middle.x() - 6, middle.y() - 6, 12, 12))
        for depth, at, _view, axis, positive in cones:
            if depth < 0:
                cone(at, axis, positive)
        painter.setPen(QColor("#e8eaee"))
        projection = tr("正交") if self.ortho else tr("透视")
        label = (projection if self.view_name == "free"
                 else f"{tr(VIEW_NAMES[self.view_name])} · {projection}")
        painter.drawText(QRectF(middle.x() - 60, middle.y() + 40, 120, 18),
                         Qt.AlignmentFlag.AlignCenter, label)


def _size(value: float) -> float:
    return max(shortcuts.SIZE_MIN, min(shortcuts.SIZE_MAX, value))


def _angle(center: QPointF, point: QPointF) -> float:
    """屏幕上的角度（度），y 轴翻上来。"""
    return math.degrees(math.atan2(center.y() - point.y(), point.x() - center.x()))


def _segment_distance(p: QPointF, a: QPointF, b: QPointF) -> float:
    ux, uy = b.x() - a.x(), b.y() - a.y()
    square = ux * ux + uy * uy
    t = 0.0 if square == 0 else max(0.0, min(1.0, ((p.x() - a.x()) * ux
                                                   + (p.y() - a.y()) * uy) / square))
    return math.hypot(p.x() - a.x() - t * ux, p.y() - a.y() - t * uy)


def _hull(points: list[QPointF]) -> list[QPointF]:
    """凸包（单调链）：给判定区淡淡填色用。"""
    ordered = sorted(points, key=lambda p: (p.x(), p.y()))
    if len(ordered) < 3:
        return ordered

    def half(sequence: list[QPointF]) -> list[QPointF]:
        found: list[QPointF] = []
        for p in sequence:
            while len(found) >= 2 and ((found[-1].x() - found[-2].x()) * (p.y() - found[-2].y())
                                       - (found[-1].y() - found[-2].y())
                                       * (p.x() - found[-2].x())) <= 0:
                found.pop()
            found.append(p)
        return found[:-1]

    return half(ordered) + half(ordered[::-1])
