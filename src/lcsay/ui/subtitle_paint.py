"""屏幕字幕怎么画：样式、一句一块的排版，桌面窗口和 VR 画面共用。

每块左边是时间和说话人（有才画），右边是原文（可选）和译文。
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTextLayout,
    QTextOption,
)

from ..palette import CALLED, luminance, readable
from .text_units import to_index, to_units

MAX_WRAP = 3                   # 一句最多折几行，更长的只留末尾
PAD_X, PAD_Y, GAP = 14, 6, 6
HEAD_GAP = 8                   # 时间 / 说话人和正文之间
SIDE = 4                       # 左对齐时离画布左边多远
WIDEST_ARROW = "(▶▶▶)"          # 方位箭头最宽的样子，按它留位置
SPEAKER_COLOR = "#9fd0ff"      # 认出了人但没分到颜色时
CALLED_EDGE = 2.0              # 有人叫我的那一句，金边多粗
QUOTES = (("“", "”"), ("「", "」"), ("『", "』"), ("《", "》"))
WAITING = "…"                  # 还在等译文：接在半句译文后面，一个字都没有时占着那一行


@dataclass(frozen=True)
class Entry:
    text: str
    extra: str = ""            # 双语时的原文
    speaker: str = ""
    color: str = ""
    time: str = ""
    guess: str = ""            # 实时字幕里还在猜的那一段，接在 text / extra 后面画成淡色
    guess_of: str = ""         # "text" 或 "extra"：猜测接在哪一段后面
    # 下面两个只给动画用，不参与比较：这一句是谁（窗口里的行号），还在不在实时更新
    key: int = field(default=0, compare=False)
    live: bool = field(default=False, compare=False)
    waiting: bool = False      # 还在等译文（到了半句也算）：译文后面画个淡色的省略号
    spatial: str = ""          # 声音方位的箭头，排在说话人前面
    place: float | None = None  # 按声音方位摆：-1 屏幕最左 … +1 最右；None = 照样式对齐
    called: bool = False       # 这句里叫到我了：外面圈一道金边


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
    color_by_speaker: bool = True  # 译文用说话人的颜色画

    @classmethod
    def from_settings(cls, s) -> SubtitleStyle:
        return cls(
            size=int(s.subtitle_font_size), background=str(s.subtitle_background),
            bg_color=str(s.subtitle_bg_color), bg_opacity=float(s.subtitle_bg_opacity),
            radius=int(s.subtitle_radius), image=str(s.subtitle_image),
            text_color=str(s.subtitle_text_color), source_color=str(s.subtitle_source_color),
            family=str(s.subtitle_font_family), outline_color=str(s.subtitle_outline_color),
            outline=int(s.subtitle_outline), align=str(s.subtitle_align),
            color_by_speaker=bool(s.subtitle_color_by_speaker))


@dataclass
class _Block:
    head: list                  # [(文字, 颜色, 占多宽)]
    head_w: float
    rows: list                  # [(文字, 字体, 颜色, 淡色部分从第几个字起)]
    text_w: float
    wide: float
    tall: float
    key: int = 0
    live: bool = False
    place: float | None = None
    called: bool = False


def _font(pixels: int, family: str) -> QFont:
    font = QFont()
    if family:
        font.setFamily(family)
    font.setPixelSize(max(10, pixels))
    font.setBold(True)
    return font


def _width(font: QFont, text: str) -> float:
    return QFontMetricsF(font).horizontalAdvance(text)


#: 最近折过的行。一次更新里同一段字要折三遍（量高度、记上限、排位置），折行又最费时间
_wrapped: dict[tuple[str, str, float], list[tuple[str, int]]] = {}
WRAP_KEEP = 200


def _wrap(text: str, font: QFont, width: float) -> list[tuple[str, int]]:
    """折行；每行带上它在原文里的起点（用来分出「确定 / 还在猜」两段）。"""
    key = (text, font.key(), width)
    lines = _wrapped.get(key)
    if lines is None:
        if len(_wrapped) >= WRAP_KEEP:
            _wrapped.clear()
        lines = _wrapped[key] = _break_lines(text, font, width)
    return lines


def _break_lines(text: str, font: QFont, width: float) -> list[tuple[str, int]]:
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
        whole = layout.text()
        start = to_index(whole, line.textStart())
        raw = whole[start:to_index(whole, line.textStart() + line.textLength())]
        out.append((raw.strip(), start + len(raw) - len(raw.lstrip())))
    layout.endLayout()
    return out[-MAX_WRAP:]


def _lines(text: str, guess: str, font: QFont, width: float, color: str) -> list:
    """`text` 画原色，`guess` 接在后面画淡色；折行按两段合起来算。"""
    return [(t, font, color, max(0, len(text) - start))
            for t, start in _wrap(text + guess, font, width)]


def _unfinished(text: str) -> str:
    """半句译文结尾常被翻译补上句号、省略号，或者多抄一个收尾引号：去掉，换成等译文的那个省略号。"""
    while text:
        cut = text.rstrip(" ，,、。．.…⋯")
        for opening, closing in QUOTES:
            if cut.endswith(closing) and cut.count(closing) > cut.count(opening):
                cut = cut[:-1]
        if cut.endswith('"') and cut.count('"') % 2:
            cut = cut[:-1]
        if cut == text:
            break
        text = cut
    return text


def _faded(color: str) -> str:
    shade = QColor(color)
    shade.setAlphaF(0.55)
    return shade.name(QColor.NameFormat.HexArgb)


def _person(color: str, style: SubtitleStyle) -> str:
    """说话人的颜色是按深色底挑的；自己选了浅色底、又没有深色描边托着时压深一点。"""
    if style.background != "box" or style.bg_opacity < 0.5 or luminance(style.bg_color) < 0.4:
        return color
    if style.outline > 0 and luminance(style.outline_color) < 0.2:
        return color
    return readable(color, style.bg_color)


def _blocks(entries: list[Entry], width: int, style: SubtitleStyle,
            floors: dict[int, tuple[float, float]] | None = None) -> list[_Block]:
    """`floors`：实时那一句的「不许比这更小」(高, 字宽)。猜的字一会儿长一会儿短，折行数会来回变，
    整块跟着一伸一缩；说话期间只增不减，定稿后才放开。"""
    big = _font(style.size, style.family)
    small = _font(round(style.size * 0.68), style.family)
    room = max(80.0, width - 2 * PAD_X - 2 * SIDE)
    blocks = []
    for entry in entries:
        head = []
        person = _person(entry.color or SPEAKER_COLOR, style)
        if entry.time:
            head.append((entry.time, style.source_color, _width(small, entry.time)))
        if entry.spatial:               # 宽度固定：箭头随时在变，后面的字不能跟着左右抖
            head.append((entry.spatial, person,
                         max(_width(small, WIDEST_ARROW), _width(small, entry.spatial))))
        if entry.speaker:
            head.append((entry.speaker, person, _width(small, entry.speaker)))
        head_w = sum(wide + HEAD_GAP for _text, _color, wide in head)
        text_room = max(80.0, room - head_w)
        rows = []
        extra_guess = entry.guess if entry.guess_of == "extra" else ""
        text_guess = entry.guess if entry.guess_of != "extra" else ""
        if entry.extra or extra_guess:
            rows += _lines(entry.extra, extra_guess, small, text_room, style.source_color)
        tint = person if style.color_by_speaker and entry.color else style.text_color
        if entry.waiting:                      # 一个字都没有时也占着这一行，译文来了不会突然长高
            rows += _lines(_unfinished(entry.text), WAITING, big, text_room, tint)
        elif entry.text or text_guess:
            rows += _lines(entry.text, text_guess, big, text_room, tint)
        text_w = max((_width(f, t) for t, f, _c, _s in rows), default=0.0)
        tall = sum(QFontMetricsF(f).height() for _t, f, _c, _s in rows) + 2 * PAD_Y
        if floors and entry.live and entry.key in floors:
            tall = max(tall, floors[entry.key][0])
            text_w = max(text_w, floors[entry.key][1])
        blocks.append(_Block(head, head_w, rows, text_w, head_w + text_w + 2 * PAD_X, tall,
                             entry.key, entry.live, entry.place, entry.called))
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


def _pen_width(font: QFont, style: SubtitleStyle) -> float:
    return min(float(style.outline), font.pixelSize() * 0.3) if style.outline > 0 else 0.0


def _draw_path(painter: QPainter, path: QPainterPath, color: str, pen: float) -> None:
    """`pen` 大于 0 描边，否则填色。"""
    if pen <= 0:
        painter.fillPath(path, QColor(color))
        return
    stroke = QPen(QColor(color), pen)
    stroke.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.strokePath(path, stroke)


def _paint_text(painter: QPainter, x: float, baseline: float, text: str, font: QFont,
                color: str, style: SubtitleStyle, tokens: TokenCache | None = None,
                ratio: float = 1.0) -> None:
    if tokens is not None and tokens.draw(painter, x, baseline, text, font, color, style, ratio):
        return
    path = QPainterPath()
    path.addText(QPointF(x, baseline), font, text)
    pen = _pen_width(font, style)
    if pen > 0:                       # 笔画一半压在字里面，之后填色盖掉
        _draw_path(painter, path, style.outline_color, pen)
    _draw_path(painter, path, color, 0.0)


def _tokens(text: str) -> list[tuple[int, str]] | None:
    """把一行切成能分开画的小块：[(起点, 文字)]。中日韩一字一块，别的按空格分词（词里的字距、
    连写不受影响）。从右往左写的文字整行才排得对，返回 None。"""
    out: list[tuple[int, str]] = []
    start = -1
    for index, ch in enumerate(text):
        if "\u0590" <= ch <= "\u08ff" or ch in "\u200f\u202b\u202e\u2067":
            return None
        alone = ("\u2e80" <= ch <= "\u9fff" or "\uac00" <= ch <= "\ud7a3"
                 or "\uff00" <= ch <= "\uffef")
        if start >= 0 and (alone or ch.isspace()):
            out.append((start, text[start:index]))
            start = -1
        if alone:
            if ch in "\u3099\u309a" and out:         # 单独的浊点：跟前一个字一起画
                out[-1] = (out[-1][0], out[-1][1] + ch)
            else:
                out.append((index, ch))
        elif start < 0 and not ch.isspace():
            start = index
    if start >= 0:
        out.append((start, text[start:]))
    return out


class TokenCache:
    """画过的词存成小图。描边要逐笔算轮廓，一行字好几毫秒；实时字幕每来几个新字就要整块重画，
    其实只有新字是没画过的。描边和填色分开存：猜的字变成确定的，只是换个颜色。"""

    KEEP = 700                      # 三句字幕连同实时那句一般一两百个词
    MAX_BYTES = 24 << 20            # 字号调得很大时一个词就有几百 KB，光数个数不够
    PHASES = 4                      # 字的位置有小数：按四分之一像素各存一份，字距才不会忽宽忽窄

    def __init__(self) -> None:
        self._items: dict[tuple, tuple[QPixmap, int, int]] = {}
        self._bytes = 0

    def _picture(self, text: str, font: QFont, color: str, pen: float, dx: int, dy: int,
                 ratio: float) -> tuple[QPixmap, int, int]:
        key = (text, font.key(), color, pen, dx, dy, ratio)
        item = self._items.pop(key, None)
        if item is None:
            path = QPainterPath()
            path.addText(QPointF(dx / self.PHASES / ratio, dy / self.PHASES / ratio), font, text)
            edge = pen / 2 + 1
            box = path.controlPointRect().adjusted(-edge, -edge, edge, edge)
            left, top = math.floor(box.left() * ratio), math.floor(box.top() * ratio)
            pixmap = QPixmap(max(1, math.ceil(box.right() * ratio) - left),
                             max(1, math.ceil(box.bottom() * ratio) - top))
            pixmap.setDevicePixelRatio(ratio)
            pixmap.fill(QColor(0, 0, 0, 0))
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.translate(-left / ratio, -top / ratio)
            _draw_path(painter, path, color, pen)
            painter.end()
            item = (pixmap, left, top)
            self._bytes += self._size(pixmap)
            while self._items and (len(self._items) >= self.KEEP or self._bytes > self.MAX_BYTES):
                self._bytes -= self._size(self._items.pop(next(iter(self._items)))[0])
        self._items[key] = item                 # 放到最后：最久没用的先丢
        return item

    @staticmethod
    def _size(pixmap: QPixmap) -> int:
        return pixmap.width() * pixmap.height() * 4

    def draw(self, painter: QPainter, x: float, baseline: float, text: str, font: QFont,
             color: str, style: SubtitleStyle, ratio: float) -> bool:
        """画一行；这行不能分块画时返回 False。"""
        tokens = _tokens(text)
        if tokens is None:
            return False
        shaped = QTextLayout(text, font)
        shaped.beginLayout()
        line = shaped.createLine()
        line.setLineWidth(1e6)
        shaped.endLayout()
        spots = []
        for start, token in tokens:
            at: Any = line.cursorToX(to_units(text, start))     # 类型桩写的是 object
            offset = float(at[0] if isinstance(at, tuple) else at)
            spots.append((token, *self._snap((x + offset) * ratio), *self._snap(baseline * ratio)))
        pen = _pen_width(font, style)
        layers = [(style.outline_color, pen)] if pen > 0 else []
        for shade, wide in (*layers, (color, 0.0)):     # 先描完整行的边再填色，边不会压到旁边的字
            for token, left, dx, top, dy in spots:
                pixmap, ox, oy = self._picture(token, font, shade, wide, dx, dy, ratio)
                painter.drawPixmap(QPointF((left + ox) / ratio, (top + oy) / ratio), pixmap)
        return True

    def _snap(self, value: float) -> tuple[int, int]:
        whole, part = divmod(round(value * self.PHASES), self.PHASES)
        return whole, part


def layout(entries: list[Entry], width: int, bottom: float, style: SubtitleStyle,
           floors: dict[int, tuple[float, float]] | None = None,
           field: tuple[float, float] | None = None) -> list[tuple[_Block, QRectF]]:
    """每一块和它的位置，顺序同 `entries`；贴着 `bottom` 往上排。

    `field`：整块屏幕的左右边在哪（坐标同 0..width），按声音方位摆的句子在这个范围里挪，
    整块留在屏幕内。
    """
    out = []
    y = bottom
    for block in reversed(_blocks(entries, width, style, floors)):
        y -= block.tall
        left = SIDE if style.align == "left" else (width - block.wide) / 2
        if block.place is not None:
            low, high = field or (0.0, float(width))
            center = low + (block.place + 1) / 2 * (high - low)
            left = max(low + SIDE, min(high - SIDE - block.wide, center - block.wide / 2))
        out.append((block, QRectF(left, y, block.wide, block.tall)))
        y -= GAP
    return out[::-1]


def paint_block(painter: QPainter, block: _Block, rect: QRectF, style: SubtitleStyle,
                tokens: TokenCache | None = None, ratio: float = 1.0) -> None:
    """把一块画在 `rect` 的位置上。"""
    small = _font(round(style.size * 0.68), style.family)
    left, y = rect.left(), rect.top()
    _paint_background(painter, rect, style)
    if block.called:
        painter.setPen(QPen(QColor(CALLED), CALLED_EDGE))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        inner = rect.adjusted(CALLED_EDGE / 2, CALLED_EDGE / 2, -CALLED_EDGE / 2, -CALLED_EDGE / 2)
        painter.drawRoundedRect(inner, style.radius, style.radius)
    text_x = left + PAD_X + block.head_w
    line_y = y + PAD_Y
    first = True
    for text, font, color, split in block.rows:
        metrics = QFontMetricsF(font)
        baseline = line_y + metrics.ascent()
        if first:                       # 时间和说话人跟第一行对齐
            head_x = left + PAD_X
            for item, item_color, wide in block.head:
                spare = (wide - _width(small, item)) / 2
                _paint_text(painter, head_x + spare, baseline, item, small, item_color, style,
                            tokens, ratio)
                head_x += wide + HEAD_GAP
            first = False
        # 左边挂着时间 / 说话人时正文齐头排，折行居中会显得歪
        spare = (0.0 if style.align == "left" or block.head
                 else (block.text_w - _width(font, text)) / 2)
        if split >= len(text):
            _paint_text(painter, text_x + spare, baseline, text, font, color, style,
                        tokens, ratio)
        else:                           # 后半截是还在猜的：淡色
            _paint_text(painter, text_x + spare, baseline, text[:split], font, color, style,
                        tokens, ratio)
            _paint_text(painter, text_x + spare + _width(font, text[:split]), baseline,
                        text[split:], font, _faded(color), style, tokens, ratio)
        line_y += metrics.height()


class BlockCache:
    """一块字幕画好的样子，动画期间每帧只是把它贴到新位置。

    描边的字是一笔一笔的矢量路径，每块每帧重画要几十毫秒（比 16 ms 一帧的预算还长），
    动起来就一卡一卡的。块的内容和样式没变时，画一次存成图，之后每帧只是贴图。
    """

    MARGIN = 4                      # 图比块大一圈，描边和抗锯齿的边不会被切

    def __init__(self) -> None:
        self._items: dict[tuple, QPixmap] = {}
        self._used: set[tuple] = set()
        self._tokens = TokenCache()

    @staticmethod
    def _key(block: _Block, style: SubtitleStyle, ratio: float) -> tuple:
        rows = tuple((text, font.key(), color, split) for text, font, color, split in block.rows)
        return (rows, tuple(block.head), block.head_w, block.text_w, block.wide, block.tall,
                block.called, style, round(ratio, 3))

    def draw(self, painter: QPainter, block: _Block, rect: QRectF, style: SubtitleStyle,
             ratio: float = 1.0, alpha: float = 1.0) -> None:
        key = self._key(block, style, ratio)
        pixmap = self._items.get(key)
        if pixmap is None:
            pixmap = self._render(block, style, ratio)
            self._items[key] = pixmap
        self._used.add(key)
        margin = self.MARGIN
        # 位置对齐到设备像素（高分屏、VR 的 2 倍画布上就是半个逻辑像素），一步一步走
        left = round((rect.left() - margin) * ratio) / ratio
        top = round((rect.top() - margin) * ratio) / ratio
        if alpha <= 0:
            return
        painter.setOpacity(alpha)
        painter.drawPixmap(QPointF(left, top), pixmap)
        painter.setOpacity(1.0)

    def _render(self, block: _Block, style: SubtitleStyle, ratio: float) -> QPixmap:
        margin = self.MARGIN
        width, height = int(block.wide + 0.999) + 2 * margin, int(block.tall + 0.999) + 2 * margin
        pixmap = QPixmap(round(width * ratio), round(height * ratio))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(QColor(0, 0, 0, 0))
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_block(painter, block, QRectF(margin, margin, block.wide, block.tall), style,
                    self._tokens, ratio)
        painter.end()
        return pixmap

    def end_frame(self) -> None:
        """这一帧没用到的图扔掉（实时句每 200 ms 换一次内容，不扔会一直涨）。"""
        if len(self._items) > len(self._used):
            self._items = {k: v for k, v in self._items.items() if k in self._used}
        self._used = set()


def paint(painter: QPainter, entries: list[Entry], width: int, bottom: float,
          style: SubtitleStyle) -> list[QRectF]:
    """贴着 `bottom` 往上画，返回每一块占的位置（桌面窗口拿它判断鼠标在不在字幕上）。"""
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    rects = []
    for block, rect in layout(entries, width, bottom, style):
        rects.append(rect)
        paint_block(painter, block, rect, style)
    return rects
