"""同声传译示意图：对方听到的「麦克风」是怎么来的。

原生画出来，不用位图：深色 / 浅色主题都清楚，文字走 tr()，换语言也跟着换。
坐标是 628 × 376 的设计稿，实际按控件宽度等比缩放。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from ...i18n import tr
from ..theme import Tokens, current_tokens

DESIGN_W, DESIGN_H = 628.0, 376.0

#: 通用的几种颜色里，主题表里没有的那几个：(深色, 浅色)
_PURPLE = ("#b79cff", "#6d3fd8")
_GRAY = ("#4a5766", "#64748b")


def _color(text: str) -> QColor:
    """#rrggbb 或 rgba(r,g,b,a) → QColor。"""
    if text.startswith("rgba"):
        r, g, b, a = [part.strip() for part in text[text.index("(") + 1:text.index(")")].split(",")]
        return QColor(int(r), int(g), int(b), round(float(a) * 255))
    return QColor(text)


class VoiceFlowDiagram(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(480)
        self.setFixedHeight(round(580 * DESIGN_H / DESIGN_W))
        self.setAccessibleName(tr("同声传译示意图"))
        self.setAccessibleDescription(
            tr("你的原声直接送进虚拟声卡，译文朗读约 1 秒后混进同一路，VRChat 把它当作麦克风。"))

    def resizeEvent(self, event) -> None:
        self.setFixedHeight(round(self.width() * DESIGN_H / DESIGN_W))
        super().resizeEvent(event)

    # ---------- 小工具 ----------
    @staticmethod
    def _pen(color: QColor, width: float = 1.4, dash: bool = False) -> QPen:
        pen = QPen(color, width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        if dash:
            pen.setStyle(Qt.PenStyle.DashLine)
        return pen

    @staticmethod
    def _text(p: QPainter, rect: QRectF, text: str, size: float, color: QColor, bold: bool = False,
              align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignCenter) -> None:
        """写字；放不下就一路缩小到 7.5 像素，免得别的语言（更长）溢出盒子。"""
        flags = int(align | Qt.TextFlag.TextWordWrap)
        font = QFont(p.font())
        font.setBold(bold)
        pixel = size
        while True:
            font.setPixelSize(max(7, round(pixel)))
            p.setFont(font)
            need = p.fontMetrics().boundingRect(rect.toRect(), flags, text)
            if (need.height() <= rect.height() + 1 and need.width() <= rect.width() + 1) \
                    or pixel <= 7.5:
                break
            pixel -= 0.5
        p.setPen(color)
        p.drawText(rect, flags, text)

    def _box(self, p: QPainter, rect: QRectF, fill: QColor, edge: QColor, radius: float = 8,
             width: float = 1.4) -> None:
        p.setPen(self._pen(edge, width))
        p.setBrush(fill)
        p.drawRoundedRect(rect, radius, radius)

    def _arrow(self, p: QPainter, points: list[tuple[float, float]], color: QColor,
               width: float = 1.8, dash: bool = False) -> None:
        """折线，最后一段带箭头。"""
        path = QPainterPath(QPointF(*points[0]))
        for x, y in points[1:]:
            path.lineTo(x, y)
        p.setPen(self._pen(color, width, dash))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        (x0, y0), (x1, y1) = points[-2], points[-1]
        dx, dy = x1 - x0, y1 - y0
        length = max(1.0, (dx * dx + dy * dy) ** 0.5)
        ux, uy = dx / length, dy / length
        size = 6.0
        bx, by = x1 - ux * size, y1 - uy * size            # 箭头底边的中点
        wing = size * 0.6
        head = QPolygonF([QPointF(x1, y1), QPointF(bx - uy * wing, by + ux * wing),
                          QPointF(bx + uy * wing, by - ux * wing)])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawPolygon(head)

    @staticmethod
    def _mic(p: QPainter, cx: float, top: float, color: QColor) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(cx - 6, top, 12, 22), 6, 6)
        p.setBrush(Qt.BrushStyle.NoBrush)
        pen = QPen(color, 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(QRectF(cx - 11, top + 6, 22, 22), 180 * 16, 180 * 16)
        p.drawLine(QPointF(cx, top + 28), QPointF(cx, top + 34))
        p.drawLine(QPointF(cx - 6, top + 34), QPointF(cx + 6, top + 34))

    # ---------- 画 ----------
    def paintEvent(self, _event) -> None:
        tokens: Tokens = current_tokens()
        dark = tokens.is_dark
        text, dim = _color(tokens.text), _color(tokens.dim)
        edge, plate = _color(tokens.border), _color(tokens.alt)
        blue, blue_text = _color(tokens.accent), _color(tokens.accent_text)
        blue_soft = _color(tokens.accent_soft)
        purple = QColor(_PURPLE[0] if dark else _PURPLE[1])
        purple_soft = QColor(purple)
        purple_soft.setAlpha(34)
        gray = QColor(_GRAY[0] if dark else _GRAY[1])
        white = QColor("#ffffff")

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        scale = self.width() / DESIGN_W
        p.scale(scale, scale)
        r = QRectF
        t = self._text
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter

        # 真麦克风
        self._box(p, r(0, 62, 84, 100), plate, edge)
        self._mic(p, 42, 70, text)
        t(p, r(2, 112, 80, 28), tr("你的真麦克风"), 11, text, True)
        t(p, r(2, 138, 80, 22), tr("你照常说中文"), 9.5, dim)

        # LCSAY 方框
        self._box(p, r(98, 0, 274, 196), blue_soft, blue, 14, 1.6)
        t(p, r(110, 6, 250, 20), tr("LCSAY（要一直开着）"), 12, blue_text, True, left)

        # ① 原声直通
        t(p, r(112, 28, 246, 30), tr("① 原声直通：原样送过去，基本没延迟"), 10, text, True, left)
        self._arrow(p, [(84, 88), (92, 88), (92, 62), (372, 62), (372, 104)], gray, 2.0)

        # ② 识别 → 翻译 → 朗读
        for x, w, label in ((108, 58, tr("语音识别")), (180, 46, tr("翻译")),
                            (240, 66, tr("朗读 TTS"))):
            self._box(p, r(x, 100, w, 36), plate, edge, 7)
            t(p, r(x, 100, w, 36), label, 11.5, text, True)
        self._arrow(p, [(84, 118), (106, 118)], blue)
        self._arrow(p, [(167, 118), (178, 118)], blue)
        self._arrow(p, [(227, 118), (238, 118)], blue)
        self._arrow(p, [(307, 118), (356, 118)], purple, 2.0)
        t(p, r(100, 142, 140, 44), tr("② 译文朗读：说完大约 1 秒后才出声"), 10, blue_text,
          True, left)
        t(p, r(314, 84, 54, 26), tr("混在一起"), 9.5, purple, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(purple)
        p.drawEllipse(QPointF(372, 118), 12, 12)
        pen = QPen(white, 2.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(366, 118), QPointF(378, 118))
        p.drawLine(QPointF(372, 112), QPointF(372, 124))

        # 听到朗读的自己的耳机
        self._arrow(p, [(273, 136), (273, 212)], blue, 1.8, dash=True)
        self._box(p, r(203, 214, 140, 48), plate, edge, 9)
        t(p, r(205, 217, 136, 22), tr("你自己的耳机"), 11, text, True)
        t(p, r(205, 238, 136, 20), tr("能听到朗读了什么"), 9.5, dim)

        # VB-CABLE
        self._arrow(p, [(384, 118), (406, 118)], purple, 2.0)
        self._box(p, r(398, 60, 122, 112), purple_soft, purple, 30, 1.6)
        t(p, r(406, 66, 106, 18), "VB-CABLE", 12, purple, True)
        t(p, r(406, 82, 106, 22), tr("一根看不见的音频线"), 9, dim)
        for y, label in ((106, "CABLE Input"), (138, "CABLE Output")):
            self._box(p, r(412, y, 94, 24), plate, purple, 7, 1.2)
            t(p, r(412, y, 94, 24), label, 10, text, True)

        # VRChat
        self._arrow(p, [(520, 150), (538, 150)], purple, 2.0)
        self._box(p, r(538, 100, 90, 76), plate, edge, 9)
        t(p, r(540, 104, 86, 20), "VRChat", 12, text, True)
        t(p, r(540, 124, 86, 16), tr("麦克风要选"), 9.5, dim)
        t(p, r(540, 140, 86, 30), "CABLE Output", 10, purple, True)
        self._arrow(p, [(583, 178), (583, 204)], purple, 2.0)
        self._box(p, r(538, 206, 90, 30), purple, purple, 9)
        t(p, r(538, 206, 90, 30), tr("对方听到"), 12, white, True)

        # 时间线
        self._box(p, r(0, 274, 628, 102), plate, edge, 12)
        t(p, r(14, 280, 400, 20), tr("对方耳朵里实际听到的顺序"), 11.5, text, True, left)
        t(p, r(14, 304, 82, 22), tr("① 你的原声"), 10, dim, False, left)
        t(p, r(14, 330, 82, 22), tr("② 译文朗读"), 10, dim, False, left)
        self._box(p, r(100, 304, 232, 22), gray, gray, 6)
        t(p, r(100, 304, 232, 22), "「大家好，很高兴认识你们」", 10.5, white, True)
        self._box(p, r(388, 330, 224, 22), blue, blue, 6)
        t(p, r(388, 330, 224, 22), "“Hi everyone, nice to meet you”", 10.5, white, True)
        p.setPen(self._pen(dim, 1.0, True))
        p.drawLine(QPointF(332, 300), QPointF(332, 356))
        p.drawLine(QPointF(388, 300), QPointF(388, 356))
        t(p, r(334, 304, 54, 22), tr("约 1 秒"), 10, dim)
        self._arrow(p, [(100, 360), (562, 360)], dim, 1.2)
        t(p, r(568, 352, 46, 16), tr("时间"), 9, dim, False, left)
        p.end()
