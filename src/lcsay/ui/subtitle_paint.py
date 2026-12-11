"""屏幕字幕怎么画：样式、一句一块的排版，桌面窗口和 VR 画面共用。

每块左边是时间和说话人（有才画），右边是原文（可选）和译文。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QTextLayout,
    QTextOption,
)

MAX_WRAP = 3                   # 一句最多折几行，更长的只留末尾
PAD_X, PAD_Y, GAP = 14, 6, 6
HEAD_GAP = 8                   # 时间 / 说话人和正文之间
SIDE = 4                       # 左对齐时离画布左边多远
SPEAKER_COLOR = "#9fd0ff"      # 认出了人但没分到颜色时


@dataclass(frozen=True)
class Entry:
    text: str
    extra: str = ""            # 双语时的原文
    speaker: str = ""
    color: str = ""
    time: str = ""


@dataclass(frozen=True)
class SubtitleStyle:
    size: int = 28
    background: str = "box"        # box 纯色底 | clear 不要底 | image 图片底
    bg_color: str = "#000000"
    bg_opacity: float = 0.67       # 只管底色和底图，字不跟着变淡
    radius: int = 10
    image: str = ""
    text_color: str = "#ffffff"
    source_color: str = "#d0d0d0"
    family: str = ""               # 空 = 跟界面一样
    outline_color: str = "#000000"
    outline: int = 5               # 描边粗细（像素），0 = 不描
    align: str = "center"          # center | left

    @classmethod
    def from_settings(cls, s) -> SubtitleStyle:
        return cls(
            size=int(s.subtitle_font_size), background=str(s.subtitle_background),
            bg_color=str(s.subtitle_bg_color), bg_opacity=float(s.subtitle_bg_opacity),
            radius=int(s.subtitle_radius), image=str(s.subtitle_image),
            text_color=str(s.subtitle_text_color), source_color=str(s.subtitle_source_color),
            family=str(s.subtitle_font_family), outline_color=str(s.subtitle_outline_color),
            outline=int(s.subtitle_outline), align=str(s.subtitle_align))


@dataclass
class _Block:
    head: list                  # [(文字, 颜色)]
    head_w: float
    rows: list                  # [(文字, 字体, 颜色)]
    text_w: float
    wide: float
    tall: float


def _font(pixels: int, family: str) -> QFont:
    font = QFont()
    if family:
        font.setFamily(family)
    font.setPixelSize(max(10, pixels))
    font.setBold(True)
    return font


def _width(font: QFont, text: str) -> float:
    return QFontMetricsF(font).horizontalAdvance(text)


def _wrap(text: str, font: QFont, width: float) -> list[str]:
    layout = QTextLayout(text.replace("\n", " "), font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    layout.beginLayout()
    out = []
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(width)
        out.append(layout.text()[line.textStart():line.textStart() + line.textLength()].strip())
    layout.endLayout()
    return out[-MAX_WRAP:]


def _blocks(entries: list[Entry], width: int, style: SubtitleStyle) -> list[_Block]:
    big = _font(style.size, style.family)
    small = _font(round(style.size * 0.68), style.family)
    room = max(80.0, width - 2 * PAD_X - 2 * SIDE)
    blocks = []
    for entry in entries:
        head = []
        if entry.time:
            head.append((entry.time, style.source_color))
        if entry.speaker:
            head.append((entry.speaker, entry.color or SPEAKER_COLOR))
        head_w = sum(_width(small, text) + HEAD_GAP for text, _color in head)
        text_room = max(80.0, room - head_w)
        rows = []
        if entry.extra:
            rows += [(t, small, style.source_color)
                     for t in _wrap(entry.extra, small, text_room)]
        rows += [(t, big, style.text_color) for t in _wrap(entry.text, big, text_room)]
        text_w = max((_width(f, t) for t, f, _c in rows), default=0.0)
        tall = sum(QFontMetricsF(f).height() for _t, f, _c in rows)
        blocks.append(_Block(head, head_w, rows, text_w,
                             head_w + text_w + 2 * PAD_X, tall + 2 * PAD_Y))
    return blocks


def height_for(entries: list[Entry], width: int, style: SubtitleStyle) -> int:
    blocks = _blocks(entries, width, style)
    return int(sum(b.tall for b in blocks) + GAP * max(0, len(blocks) - 1) + 0.999)


@lru_cache(maxsize=4)
def _load_image(path: str, _stamp: float) -> QImage:
    return QImage(path)


def background_image(path: str) -> QImage | None:
    """底图；文件没了或打不开返回 None（退回纯色底）。"""
    if not path:
        return None
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return None
    image = _load_image(path, stamp)
    return None if image.isNull() else image


def _paint_background(painter: QPainter, rect: QRectF, style: SubtitleStyle) -> None:
    if style.background == "clear":
        return
    shape = QPainterPath()
    shape.addRoundedRect(rect, style.radius, style.radius)
    painter.save()
    painter.setOpacity(painter.opacity() * style.bg_opacity)
    image = background_image(style.image) if style.background == "image" else None
    if image is None:
        painter.fillPath(shape, QColor(style.bg_color))
    else:                                   # 铺满这一块，多出来的裁掉
        scale = max(rect.width() / image.width(), rect.height() / image.height())
        w, h = rect.width() / scale, rect.height() / scale
        source = QRectF((image.width() - w) / 2, (image.height() - h) / 2, w, h)
        painter.setClipPath(shape)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(rect, image, source)
    painter.restore()


def _paint_text(painter: QPainter, x: float, baseline: float, text: str, font: QFont,
                color: str, style: SubtitleStyle) -> None:
    path = QPainterPath()
    path.addText(QPointF(x, baseline), font, text)
    if style.outline > 0:             # 笔画一半压在字里面，之后填色盖掉
        pen = QPen(QColor(style.outline_color),
                   min(float(style.outline), font.pixelSize() * 0.3))
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.strokePath(path, pen)
    painter.fillPath(path, QColor(color))


def paint(painter: QPainter, entries: list[Entry], width: int, bottom: float,
          style: SubtitleStyle) -> list[QRectF]:
    """贴着 `bottom` 往上画，返回每一块占的位置（桌面窗口拿它判断鼠标在不在字幕上）。"""
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    small = _font(round(style.size * 0.68), style.family)
    y = bottom
    rects: list[QRectF] = []
    for block in reversed(_blocks(entries, width, style)):
        y -= block.tall
        left = SIDE if style.align == "left" else (width - block.wide) / 2
        rect = QRectF(left, y, block.wide, block.tall)
        rects.append(rect)
        _paint_background(painter, rect, style)
        text_x = left + PAD_X + block.head_w
        line_y = y + PAD_Y
        first = True
        for text, font, color in block.rows:
            metrics = QFontMetricsF(font)
            baseline = line_y + metrics.ascent()
            if first:                       # 时间和说话人跟第一行对齐
                head_x = left + PAD_X
                for item, item_color in block.head:
                    _paint_text(painter, head_x, baseline, item, small, item_color, style)
                    head_x += _width(small, item) + HEAD_GAP
                first = False
            # 左边挂着时间 / 说话人时正文齐头排，折行居中会显得歪
            spare = (0.0 if style.align == "left" or block.head
                     else (block.text_w - _width(font, text)) / 2)
            _paint_text(painter, text_x + spare, baseline, text, font, color, style)
            line_y += metrics.height()
        y -= GAP
    return rects[::-1]
