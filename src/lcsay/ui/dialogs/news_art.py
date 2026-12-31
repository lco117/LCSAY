"""「这次更新多了什么」每一条上面的小图：现画的，跟着主题走，字是例句，不用翻译。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

from .. import icons, pin_window  # noqa: F401  (齿轮图标是 pin_window 登记的)
from ..brand import LOGO_RATIO, draw_logo
from ..theme import Tokens

W, H = 316, 124
_LEFT = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
_CENTER = int(Qt.AlignmentFlag.AlignCenter)
#: 字幕压在游戏画面上，不跟主题：一直是深底白字
_SUB_BG, _SUB_FG, _SUB_DIM = "#e60e1318", "#f3f7fb", "#a9b7c6"


class _Pen:
    def __init__(self, painter: QPainter, tokens: Tokens, key: str) -> None:
        self.p, self.t, self.key = painter, tokens, key

    def box(self, x: float, y: float, w: float, h: float, fill: str, radius: float = 8,
            edge: str = "", alpha: float = 1.0) -> None:
        color = QColor(fill)
        color.setAlphaF(color.alphaF() * alpha)
        self.p.setBrush(color)
        self.p.setPen(QPen(QColor(edge), 1) if edge else Qt.PenStyle.NoPen)
        self.p.drawRoundedRect(QRectF(x, y, w, h), radius, radius)

    def text(self, x: float, y: float, w: float, text: str, color: str, px: int = 11,
             bold: bool = False, align: int = _LEFT) -> float:
        """返回字占了多宽。"""
        font = QFont(self.p.font())
        font.setPixelSize(px)
        font.setBold(bold)
        self.p.setFont(font)
        self.p.setPen(QColor(color))
        self.p.drawText(QRectF(x, y, w, px * 1.6), align, text)
        return self.p.fontMetrics().horizontalAdvance(text)

    def icon(self, name: str, x: float, y: float, color: str, size: int = 14) -> None:
        self.p.drawPixmap(QPointF(x, y), icons.icon(name, color, size).pixmap(size, size))

    def person(self, x: float, y: float, color: str, alpha: float = 1.0) -> None:
        self.p.setOpacity(alpha)
        self.p.setPen(Qt.PenStyle.NoPen)
        self.p.setBrush(QColor(color))
        self.p.drawEllipse(QPointF(x, y), 11, 11)
        body = QPainterPath()
        body.addRoundedRect(QRectF(x - 17, y + 14, 34, 46), 15, 15)
        self.p.drawPath(body)
        self.p.setOpacity(1.0)

    def room(self) -> None:
        """游戏里的房间：夜色和地板。"""
        sky = QLinearGradient(0, 0, 0, H)
        sky.setColorAt(0.0, QColor("#2b3f63"))
        sky.setColorAt(0.7, QColor("#6b6f9c"))
        self.p.fillRect(QRectF(0, 0, W, H), sky)
        self.p.fillRect(QRectF(0, H * 0.74, W, H), QColor("#39415f"))


def _recall(d: _Pen) -> None:
    d.room()
    d.person(262, 42, "#8fb4e8")
    d.box(14, 26, 206, 72, _SUB_BG)
    rows = (("22:06", "Did you see the lake?"), ("22:07", "Let's take a photo!"),
            ("22:07", "I'll open a portal."))
    for i, (when, said) in enumerate(rows):
        d.text(24, 32 + i * 20, 34, when, _SUB_DIM, 9)
        d.text(56, 31 + i * 20, 160, said, _SUB_FG, 11)
    if d.key:
        d.box(14, 6, 104, 16, _SUB_BG, 5)
        d.text(14, 6, 104, d.key, _SUB_FG, 9, True, _CENTER)


def _still(d: _Pen) -> None:
    d.room()
    for x, alpha in ((84, 0.25), (150, 0.45), (222, 1.0)):      # 人走过去了
        d.person(x, 34, "#f0b27a", alpha)
    d.box(28, 82, 136, 26, _SUB_BG)                             # 字幕还在开口的地方
    d.text(40, 86, 120, "Wait for me!", _SUB_FG, 12, True)
    d.p.setPen(QPen(QColor(_SUB_FG), 1.6, Qt.PenStyle.DashLine))
    d.p.drawLine(QPointF(108, 16), QPointF(196, 16))
    d.p.setPen(QPen(QColor(_SUB_FG), 1.6))
    d.p.drawPolyline([QPointF(190, 11), QPointF(196, 16), QPointF(190, 21)])


def _pages(d: _Pen) -> None:
    t = d.t
    for x, rows in ((14, ("I am so happy today,", "I met you. But why", "am I also sad?")),
                    (166, ("Because you are not", "here with me.", "See you tomorrow!"))):
        d.box(x, 18, 136, 70, t.surface, 12, t.border)
        for i, row in enumerate(rows):
            fresh = x > 100 and i == 2                          # 接在后面的下一句
            if fresh:
                d.box(x + 7, 63, 122, 19, t.accent, 6, alpha=0.22)
            d.text(x + 12, 24 + i * 20, 118, row, t.accent if fresh else t.text, 11, fresh)
    for x, page in ((14, "1 / 2"), (166, "2 / 2")):
        d.text(x, 94, 136, page, t.dim, 10, align=_CENTER)


def _dictation(d: _Pen) -> None:
    t = d.t
    d.box(14, 12, 288, 52, t.surface, 8, t.border)              # 正在打字的窗口
    wide = d.text(26, 27, 260, "I'll be there in ten minutes", t.text, 13)
    d.p.fillRect(QRectF(29 + wide, 28, 1.6, 18), QColor(t.accent))
    d.box(40, 78, 236, 34, t.surface, 12, t.border)
    d.box(47, 83, 24, 24, t.danger, 12)
    d.icon("mic", 52, 88, "#ffffff")
    d.text(80, 86, 120, "in ten minutes", t.text, 11)
    for i, tall in enumerate((6, 12, 17, 9, 14, 7)):
        d.box(196 + i * 6, 95 - tall / 2, 3, tall, t.accent, 1.5)
    d.icon("gear", 240, 88, t.dim)
    d.icon("close", 257, 88, t.dim)


def _picture(d: _Pen) -> None:
    t = d.t
    d.box(58, 8, 200, 108, t.bg, 8, t.border)
    d.box(70, 18, 18, 18, "#2fb27a", 9)
    d.box(94, 17, 92, 22, t.surface, 9, t.border)
    d.text(102, 19, 84, "写真撮ろう！", t.text, 11)
    d.box(228, 48, 18, 18, "#4da3ff", 9)
    d.box(132, 47, 90, 22, t.accent, 9, alpha=0.28)
    d.text(140, 49, 80, "Good idea!", t.text, 11)
    draw_logo(d.p, QRectF(70, 90, 15 * LOGO_RATIO, 15), t.is_dark)
    d.text(150, 90, 100, "lcsay.lamacoco.live", t.dim, 8,
           align=int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))


def _search(d: _Pen) -> None:
    t = d.t
    d.box(34, 12, 248, 100, t.surface, 10, t.border)
    d.icon("search", 46, 22, t.dim)
    d.box(228, 20, 44, 18, t.bg, 5, t.border)
    d.text(228, 20, 44, "Ctrl+K", t.dim, 9, align=_CENTER)
    d.p.fillRect(QRectF(66, 21, 1.6, 16), QColor(t.accent))
    d.p.fillRect(QRectF(34, 45, 248, 1), QColor(t.border))
    for i, (name, wide) in enumerate((("output", 120), ("mic", 92), ("gear", 140))):
        y = 51 + i * 19
        if not i:
            d.box(40, y, 236, 18, t.accent, 6, alpha=0.22)
        d.icon(name, 48, y + 2, t.accent if not i else t.dim)
        d.box(70, y + 6, wide, 6, t.text if not i else t.dim, 3, alpha=0.8 if not i else 0.4)


def _smaller(d: _Pen) -> None:
    """同样一小时录音占多大：条越短越小。"""
    t = d.t
    for y, name, size, wide, new in ((18, "WAV", "115 MB", 272, False),
                                     (68, "Opus 24k", "10.6 MB", 25, True)):
        d.text(22, y, 120, name, t.text, 12, new)
        d.text(194, y, 100, size, t.accent if new else t.dim, 12, new,
               align=int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
        d.box(22, y + 23, 272, 10, t.surface, 5, t.border)
        d.box(22, y + 23, wide, 10, t.accent if new else t.dim, 5, alpha=1.0 if new else 0.55)


def _faster(d: _Pen) -> None:
    """认同一句话要的时间：条越短越快。"""
    t = d.t
    for y, name, wide, new in ((18, "Qwen3-ASR 0.6B", 272, False),
                               (68, "Cohere 2 Nano", 136, True)):
        d.text(22, y, 200, name, t.text, 12, new)
        d.box(22, y + 23, 272, 10, t.surface, 5, t.border)
        d.box(22, y + 23, wide, 10, t.accent if new else t.dim, 5, alpha=1.0 if new else 0.55)


def _voices(d: _Pen) -> None:
    t = d.t
    d.box(22, 16, 272, 48, t.surface, 12, t.border)
    d.box(32, 26, 28, 28, t.accent, 14)
    d.icon("speaker", 38, 32, "#ffffff", 16)
    d.text(72, 29, 130, "おはよう！", t.text, 14, True)
    for i, tall in enumerate((8, 16, 24, 14, 20, 28, 18, 10, 20, 12, 6)):
        d.box(200 + i * 7, 40 - tall / 2, 3, tall, t.accent, 1.5)
    x = 22.0
    for name, wide in (("Mio", 56), ("DeepSeek", 88), ("Qwen-Audio 3.1", 116)):
        mine = name == "Mio"
        d.box(x, 80, wide, 26, t.accent if mine else t.surface, 13, "" if mine else t.border,
              alpha=0.24 if mine else 1.0)
        d.text(x, 84, wide, name, t.accent if mine else t.text, 11, mine, _CENTER)
        x += wide + 6


ARTS: dict[str, Callable[[_Pen], None]] = {
    "faster": _faster, "voices": _voices, "recall": _recall,
    "still": _still, "pages": _pages, "dictation": _dictation,
    "picture": _picture, "search": _search, "smaller": _smaller}


def draw(name: str, tokens: Tokens, ratio: float, key: str = "") -> QPixmap:
    """`key`：画面里要写的热键（没设就不写）。"""
    out = QPixmap(round(W * ratio), round(H * ratio))
    out.setDevicePixelRatio(ratio)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
                           | QPainter.RenderHint.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, W, H), 10, 10)
    painter.setClipPath(clip)
    painter.fillRect(QRectF(0, 0, W, H), QColor(tokens.hover))
    ARTS[name](_Pen(painter, tokens, key))
    painter.end()
    return out
