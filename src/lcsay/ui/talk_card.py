"""把会话历史里的一小段对话画成一张图（宽 1080，高度跟着内容走），用来贴给朋友。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QTextLayout,
    QTextOption,
)

from ..i18n import tr
from .brand import LOGO_RATIO, draw_logo
from .recap_card import SITE, WIDTH, _font
from .theme import Tokens

MARGIN = 56.0
FACE = 72.0                     # 头像
SIDE = FACE + 22                # 气泡离左右边：头像加一点空
BUBBLE_W = 740.0                # 气泡最宽
PAD_X, PAD_Y = 30.0, 20.0
PHOTO_MAX_H = 640.0
SRC_PX, DST_PX, NAME_PX = 36, 30, 26
NEAR = 14.0                     # 同一个人接着说
APART = 34.0                    # 换了人
LOGO_H = 68.0


@dataclass(frozen=True)
class Talk:
    speaker: object             # 谁说的：相同的连着说就只画一次头像
    mine: bool
    name: str
    letter: str                 # 头像里的字
    color: str
    src: str
    dst: str = ""


class _Text:
    """一段会换行的字：先量好大小，再画。"""

    def __init__(self, text: str, px: int, width: float) -> None:
        self.layout = QTextLayout(text.replace("\n", "\u2028"), _font(px))
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.layout.setTextOption(option)
        self.layout.beginLayout()
        self.height = self.width = 0.0
        while (line := self.layout.createLine()).isValid():
            line.setLineWidth(width)
            line.setPosition(QPointF(0, self.height))
            self.height += line.height() * 1.12
            self.width = max(self.width, line.naturalTextWidth())
        self.layout.endLayout()

    def draw(self, painter: QPainter, x: float, y: float, color: str) -> None:
        painter.setPen(QColor(color))
        self.layout.draw(painter, QPointF(x, y))


class _Bubble:
    def __init__(self, talk: Talk) -> None:
        self.talk = talk
        room = BUBBLE_W - 2 * PAD_X
        self.texts = [(_Text(talk.src, SRC_PX, room), True)]
        if talk.dst:
            self.texts.append((_Text(talk.dst, DST_PX, room), False))
        self.width = max(t.width for t, _main in self.texts) + 2 * PAD_X + 2
        self.height = (sum(t.height for t, _main in self.texts) + 2 * PAD_Y
                       + 8 * (len(self.texts) - 1))

    def draw(self, painter: QPainter, x: float, y: float, tokens: Tokens) -> None:
        box = QRectF(x, y, self.width, self.height)
        painter.setPen(QPen(QColor(tokens.border), 2))
        painter.setBrush(QColor(tokens.surface))
        painter.drawRoundedRect(box, 26, 26)
        if self.talk.mine:                      # 自己的盖一层淡淡的主题色
            tint = QColor(tokens.accent)
            tint.setAlphaF(0.20)
            painter.setBrush(tint)
            painter.drawRoundedRect(box, 26, 26)
        top = y + PAD_Y
        for text, main in self.texts:
            text.draw(painter, x + PAD_X, top, tokens.text if main else tokens.dim)
            top += text.height + 8


def _photo_height(photo: QImage) -> float:
    return min(PHOTO_MAX_H, (WIDTH - 2 * MARGIN) * photo.height() / max(1, photo.width()))


def _draw_photo(painter: QPainter, photo: QImage, y: float) -> None:
    """照片铺满一整条，太高的裁掉上下。"""
    box = QRectF(MARGIN, y, WIDTH - 2 * MARGIN, _photo_height(photo))
    path = QPainterPath()
    path.addRoundedRect(box, 28, 28)
    painter.save()
    painter.setClipPath(path)
    tall = box.width() * photo.height() / max(1, photo.width())
    painter.drawImage(QRectF(box.x(), box.center().y() - tall / 2, box.width(), tall), photo)
    painter.restore()


def _draw_face(painter: QPainter, talk: Talk, x: float, y: float) -> None:
    box = QRectF(x, y, FACE, FACE)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(talk.color))
    painter.drawEllipse(box)
    painter.setFont(_font(32, True))
    painter.setPen(QColor("#10141a"))
    painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), talk.letter)


def render(talks: Sequence[Talk], tokens: Tokens, *, names: bool = False, place: str = "",
           photo: QImage | None = None, mark: bool = True) -> QImage:
    """`names`：写不写名字；`place`：最上面那行小字（世界、日期），空串不写；
    `mark`：最下面写不写图标、名字和网址。"""
    bubbles = [_Bubble(talk) for talk in talks]
    height = MARGIN
    if photo is not None:
        height += _photo_height(photo) + APART
    if place:
        height += 40 + 18
    tops: list[tuple[float, bool]] = []         # (每个气泡的位置, 是不是换了人)
    for index, bubble in enumerate(bubbles):
        fresh = index == 0 or talks[index - 1].speaker != bubble.talk.speaker
        if index:
            height += APART if fresh else NEAR
        if fresh and names and bubble.talk.name:
            height += 38
        tops.append((height, fresh))
        height += bubble.height
    height += APART + LOGO_H + MARGIN - 14 if mark else MARGIN

    image = QImage(WIDTH, round(height), QImage.Format.Format_RGB32)
    image.fill(QColor(tokens.bg))
    painter = QPainter(image)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
                           | QPainter.RenderHint.SmoothPixmapTransform)
    y = MARGIN
    if photo is not None:
        _draw_photo(painter, photo, y)
        y += _photo_height(photo) + APART
    if place:
        painter.setFont(_font(26))
        painter.setPen(QColor(tokens.dim))
        line = painter.fontMetrics().elidedText(place, Qt.TextElideMode.ElideMiddle,
                                                round(WIDTH - 2 * MARGIN))
        painter.drawText(QRectF(MARGIN, y, WIDTH - 2 * MARGIN, 40),
                         int(Qt.AlignmentFlag.AlignCenter), line)
    for bubble, (top, fresh) in zip(bubbles, tops, strict=True):
        talk = bubble.talk
        x = WIDTH - MARGIN - SIDE - bubble.width if talk.mine else MARGIN + SIDE
        if fresh:
            face_y = top
            if names and talk.name:
                face_y = top - 38
                painter.setFont(_font(NAME_PX))
                painter.setPen(QColor(talk.color))
                room = QRectF(MARGIN + SIDE + 4, face_y, WIDTH - 2 * (MARGIN + SIDE) - 8, 34)
                painter.drawText(room, int(Qt.AlignmentFlag.AlignLeft
                                           | Qt.AlignmentFlag.AlignVCenter),
                                 painter.fontMetrics().elidedText(
                                     talk.name, Qt.TextElideMode.ElideRight, round(room.width())))
            _draw_face(painter, talk, WIDTH - MARGIN - FACE if talk.mine else MARGIN, face_y)
        bubble.draw(painter, x, top, tokens)
    if mark:
        _draw_mark(painter, image.height() - MARGIN + 14 - LOGO_H, tokens)
    painter.end()
    return image


def _draw_mark(painter: QPainter, y: float, tokens: Tokens) -> None:
    foot = QRectF(MARGIN, y, WIDTH - 2 * MARGIN, LOGO_H)
    wide = LOGO_H * LOGO_RATIO
    draw_logo(painter, QRectF(foot.x(), y, wide, LOGO_H), tokens.is_dark)
    painter.setFont(_font(24))
    painter.setPen(QColor(tokens.dim))
    painter.drawText(foot.adjusted(wide + 18, 0, 0, 0),
                     int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                     tr("VRC 翻译器"))
    painter.drawText(foot, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), SITE)
