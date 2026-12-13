"""同声传译示意图：对方听到的「麦克风」是怎么来的。

两路（原声、译文朗读）汇进虚拟声卡，VRChat 从另一头拿。原生画出来，不用位图：
深色 / 浅色主题都清楚，文字走 tr()。坐标是 640 × 232 的设计稿，按控件宽度等比缩放。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from ...i18n import tr
from .. import icons
from ..theme import current_tokens

DESIGN_W, DESIGN_H = 640.0, 232.0

#: 朗读那一路的颜色（主题表里没有）：(深色, 浅色)
_PURPLE = ("#b79cff", "#6d3fd8")
_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter


def _color(text: str) -> QColor:
    """#rrggbb 或 rgba(r,g,b,a) → QColor。"""
    if text.startswith("rgba"):
        r, g, b, a = [part.strip() for part in text[text.index("(") + 1:text.index(")")].split(",")]
        return QColor(int(r), int(g), int(b), round(float(a) * 255))
    return QColor(text)


def _soft(color: QColor, alpha: int) -> QColor:
    faded = QColor(color)
    faded.setAlpha(alpha)
    return faded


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

    @staticmethod
    def _box(p: QPainter, rect: QRectF, edge: QColor, fill: QColor) -> None:
        p.setPen(QPen(edge, 1.5))
        p.setBrush(fill)
        p.drawRoundedRect(rect, 14, 14)

    @staticmethod
    def _arrow(p: QPainter, start: tuple[float, float], bend: tuple[float, float],
               end: tuple[float, float], color: QColor) -> None:
        """从 start 弯到 end 的曲线，末端水平带箭头。"""
        path = QPainterPath(QPointF(*start))
        path.cubicTo(QPointF(bend[0], start[1]), QPointF(bend[1], end[1]), QPointF(*end))
        p.setPen(QPen(color, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        x, y = end
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawPolygon(QPolygonF([QPointF(x + 7, y), QPointF(x - 3, y - 6), QPointF(x - 3, y + 6)]))

    # ---------- 画 ----------
    def paintEvent(self, _event) -> None:
        tokens = current_tokens()
        text, dim = _color(tokens.text), _color(tokens.dim)
        accent = _color(tokens.accent)
        purple = QColor(_PURPLE[0] if tokens.is_dark else _PURPLE[1])

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        scale = self.width() / DESIGN_W
        p.scale(scale, scale)
        ratio = scale * self.devicePixelRatioF()
        r, t = QRectF, self._text

        # 左边：本软件送出的两路
        t(p, r(12, 8, 300, 18), tr("本软件送出两样东西"), 12, dim, False, _LEFT)
        for y, name, title, sub, color in (
                (34, "asr", tr("你的原声"), tr("原样转送，几乎没延迟"), accent),
                (132, "translate", tr("译文朗读"), tr("说完约 1 秒后出声"), purple)):
            self._box(p, r(12, y, 196, 66), _soft(color, 120), _soft(color, 26))
            p.drawPixmap(r(26, y + 21, 24, 24),
                         icons.pixmap(name, color.name(), 24, 1.7, ratio),
                         r(0, 0, 24 * ratio, 24 * ratio))
            t(p, r(62, y + 10, 140, 24), title, 15, text, True, _LEFT)
            t(p, r(62, y + 34, 142, 26), sub, 11, dim, False, _LEFT)
        self._arrow(p, (208, 67), (240, 236), (264, 116), accent)
        self._arrow(p, (208, 165), (240, 236), (264, 116), purple)

        # 中间：虚拟声卡
        self._box(p, r(274, 76, 150, 80), _color(tokens.border), _color(tokens.alt))
        t(p, r(278, 88, 142, 26), tr("虚拟声卡"), 15, text, True)
        t(p, r(278, 116, 142, 18), "VB-CABLE", 12, dim)
        t(p, r(254, 162, 190, 18), tr("从 CABLE Input 进去"), 11, dim)
        self._arrow(p, (424, 116), (440, 440), (456, 116), dim)

        # 右边：VRChat
        self._box(p, r(466, 62, 162, 108), accent, _soft(accent, 20))
        t(p, r(470, 76, 154, 24), "VRChat", 16, text, True)
        t(p, r(470, 106, 154, 18), tr("麦克风选"), 11, dim)
        t(p, r(470, 126, 154, 24), "CABLE Output", 14, accent, True)
        t(p, r(456, 176, 182, 28), tr("对方听到：你 + 译文"), 12, text)
        t(p, r(12, 206, 616, 22), tr("本软件要开着；关掉后这一路就没有声音了。"), 11, dim)
        p.end()
