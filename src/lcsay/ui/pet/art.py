"""把 LCSAY 吉祥物画出来（蓝色聊天气泡小机器人）。纯 QPainter，不带图片素材。

角色画在 300×300 的坐标里，脚底大约在 y=290。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen

from ...pet_brain import Pose

BLUE = QColor("#4da3ff")
WHITE = QColor("#f3f7fb")
DARK = QColor("#17212b")
PINK = QColor("#ff9db5")
RED = QColor("#ff5a5f")
YELLOW = QColor("#ffcc4d")

#: 角色坐标的画布：左右和头顶留给爱心、Z 和跳起来的高度
CANVAS = QRectF(10, -34, 280, 332)
_EYES = (120.0, 180.0)


def _body_path() -> QPainterPath:
    path = QPainterPath(QPointF(150, 66))
    path.cubicTo(226, 66, 258, 122, 258, 180)
    path.cubicTo(258, 238, 216, 266, 150, 266)
    path.lineTo(112, 266)
    path.lineTo(70, 290)                        # 气泡尾巴
    path.lineTo(80, 252)
    path.cubicTo(54, 238, 42, 212, 42, 180)
    path.cubicTo(42, 122, 74, 66, 150, 66)
    path.closeSubpath()
    return path


def _heart(cx: float, cy: float, scale: float) -> QPainterPath:
    path = QPainterPath(QPointF(0, 9))
    path.cubicTo(-16, -2, -14, -14, -7, -14)
    path.quadTo(-1, -14, 0, -7)
    path.quadTo(1, -14, 7, -14)
    path.cubicTo(14, -14, 16, -2, 0, 9)
    from PySide6.QtGui import QTransform

    return QTransform().translate(cx, cy).scale(scale, scale).map(path)


def _star(cx: float, cy: float, r: float) -> QPainterPath:
    k = r * 0.12
    path = QPainterPath(QPointF(cx, cy - r))
    path.quadTo(cx + k, cy - k, cx + r, cy)
    path.quadTo(cx + k, cy + k, cx, cy + r)
    path.quadTo(cx - k, cy + k, cx - r, cy)
    path.quadTo(cx - k, cy - k, cx, cy - r)
    return path


def _outline(width: float = 7.0, color: QColor = DARK) -> QPen:
    return QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin)


def _stroke(painter: QPainter, points: list[tuple[float, float]], width: float,
            color: QColor = BLUE) -> None:
    path = QPainterPath(QPointF(*points[0]))
    if len(points) == 3:
        path.quadTo(QPointF(*points[1]), QPointF(*points[2]))
    else:
        for point in points[1:]:
            path.lineTo(QPointF(*point))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_outline(width, color))
    painter.drawPath(path)


def _fill(painter: QPainter, color: QColor) -> None:
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)


def _draw_eyes(painter: QPainter, kind: str, look_x: float, look_y: float) -> None:
    dx, dy = look_x * 9.0, look_y * 5.0
    for index, x in enumerate(_EYES):
        side = 1 if index == 0 else -1          # 左眼 +1：尖角朝中间
        cx, cy = x + dx, 164 + dy
        if kind == "open" or (kind == "wink" and index == 0):
            _fill(painter, BLUE)
            painter.drawEllipse(QPointF(cx, cy), 12, 12)
            _fill(painter, WHITE)
            painter.drawEllipse(QPointF(cx + 4, cy - 4), 4, 4)
        elif kind in ("happy", "wink"):
            _stroke(painter, [(x - 11, 170), (x, 154), (x + 11, 170)], 8)
        elif kind == "sleep":
            _stroke(painter, [(x - 12, 162), (x, 172), (x + 12, 162)], 7)
        elif kind == "err":
            _stroke(painter, [(x - 10 * side, 154), (x + 9 * side, 164), (x - 10 * side, 174)], 8)
        elif kind == "heart":
            _fill(painter, BLUE)
            painter.drawPath(_heart(x, 166, 1.05))
        elif kind == "star":
            _fill(painter, BLUE)
            painter.drawPath(_star(x, 164, 15))
        elif kind == "shock":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(_outline(5, BLUE))
            painter.drawEllipse(QPointF(x, 164), 15, 15)
            _fill(painter, BLUE)
            painter.drawEllipse(QPointF(cx, cy), 4, 4)
    if kind == "dots":
        _fill(painter, BLUE)
        for x in (126.0, 150.0, 174.0):
            painter.drawEllipse(QPointF(x, 164), 8, 8)


def _letter(painter: QPainter, x: float, y: float, text: str, size: int, alpha: float) -> None:
    font = QFont("Arial Black")
    font.setPixelSize(size)
    font.setBold(True)
    path = QPainterPath()
    path.addText(x, y, font, text)
    painter.setOpacity(alpha)
    painter.setPen(_outline(6))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    _fill(painter, BLUE)
    painter.drawPath(path)
    painter.setOpacity(1.0)


def draw(painter: QPainter, target: QRectF, pose: Pose) -> None:
    """把一帧画进 `target`（按 `CANVAS` 的比例居中缩放）。"""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    scale = min(target.width() / CANVAS.width(), target.height() / CANVAS.height())
    painter.translate(target.center())
    painter.scale(scale, scale)
    painter.translate(-CANVAS.center())

    painter.save()
    # 以脚底为支点压扁和倾斜
    painter.translate(150, 290)
    painter.rotate(pose.lean)
    painter.scale(2.0 - pose.squash, pose.squash)
    painter.translate(-150, -290 + pose.bob)

    # 天线
    painter.save()
    painter.translate(150, 66)
    painter.rotate(pose.antenna)
    painter.translate(-150, -66)
    _stroke(painter, [(150, 66), (150, 44)], 7, DARK)
    painter.setPen(_outline())
    painter.setBrush(BLUE)
    painter.drawRoundedRect(QRectF(135, 14, 30, 40), 15, 15)
    if pose.glow > 0:
        color = QColor(RED if pose.glow_color == "red" else WHITE)
        halo = QColor(color)
        halo.setAlphaF(0.30 * pose.glow)
        _fill(painter, halo)
        painter.drawEllipse(QPointF(150, 30), 17, 17)
        color.setAlphaF(0.4 + 0.6 * pose.glow)
        _fill(painter, color)
        painter.drawEllipse(QPointF(150, 30), 7, 7)
    painter.restore()

    painter.setPen(_outline())
    painter.setBrush(BLUE)
    painter.drawPath(_body_path())
    painter.setBrush(WHITE)
    painter.drawRoundedRect(QRectF(44, 157, 38, 14), 7, 7)
    painter.drawRoundedRect(QRectF(218, 157, 38, 14), 7, 7)
    painter.setBrush(DARK)
    painter.drawRoundedRect(QRectF(72, 138, 156, 52), 26, 26)      # 面罩
    _draw_eyes(painter, pose.eyes, pose.look_x, pose.look_y)
    if pose.blush:
        blush = QColor(PINK)
        blush.setAlphaF(0.85)
        _fill(painter, blush)
        painter.drawEllipse(QPointF(86, 214), 13, 7)
        painter.drawEllipse(QPointF(214, 214), 13, 7)
    painter.restore()

    if pose.hearts >= 0:
        for offset, x, size in ((0.0, 248.0, 1.5), (0.45, 54.0, 1.1), (0.7, 226.0, 0.9)):
            phase = (pose.hearts + offset) % 1.0
            painter.setOpacity(1.0 - phase)
            painter.setPen(_outline(3))
            painter.setBrush(PINK)
            painter.drawPath(_heart(x, 110 - phase * 90, size))
        painter.setOpacity(1.0)
    if pose.zzz >= 0:
        for offset, size in ((0.0, 30), (0.5, 40)):
            phase = (pose.zzz + offset) % 1.0
            _letter(painter, 218 + phase * 36, 80 - phase * 70, "Z", size,
                    max(0.0, 1.0 - phase))
    painter.restore()
