"""屏幕字幕怎么画：样式、一句一块的排版，桌面窗口和 VR 画面共用。

每块左边是时间和说话人（有才画），右边是原文（可选）和译文。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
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
    QPixmap,
    QTextLayout,
    QTextOption,
)

MAX_WRAP = 3                   # 一句最多折几行，更长的只留末尾
PAD_X, PAD_Y, GAP = 14, 6, 6
HEAD_GAP = 8                   # 时间 / 说话人和正文之间
SIDE = 4                       # 左对齐时离画布左边多远
WIDEST_ARROW = "(▶▶▶)"          # 方位箭头最宽的样子，按它留位置
SPEAKER_COLOR = "#9fd0ff"      # 认出了人但没分到颜色时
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
        raw = layout.text()[line.textStart():line.textStart() + line.textLength()]
        out.append((raw.strip(), line.textStart() + len(raw) - len(raw.lstrip())))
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
        if entry.time:
            head.append((entry.time, style.source_color, _width(small, entry.time)))
        if entry.spatial:               # 宽度固定：箭头随时在变，后面的字不能跟着左右抖
            head.append((entry.spatial, entry.color or SPEAKER_COLOR,
                         max(_width(small, WIDEST_ARROW), _width(small, entry.spatial))))
        if entry.speaker:
            head.append((entry.speaker, entry.color or SPEAKER_COLOR,
                         _width(small, entry.speaker)))
        head_w = sum(wide + HEAD_GAP for _text, _color, wide in head)
        text_room = max(80.0, room - head_w)
        rows = []
        extra_guess = entry.guess if entry.guess_of == "extra" else ""
        text_guess = entry.guess if entry.guess_of != "extra" else ""
        if entry.extra or extra_guess:
            rows += _lines(entry.extra, extra_guess, small, text_room, style.source_color)
        tint = entry.color if style.color_by_speaker and entry.color else style.text_color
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
                             entry.key, entry.live, entry.place))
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


def paint_block(painter: QPainter, block: _Block, rect: QRectF, style: SubtitleStyle) -> None:
    """把一块画在 `rect` 的位置上。"""
    small = _font(round(style.size * 0.68), style.family)
    left, y = rect.left(), rect.top()
    _paint_background(painter, rect, style)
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
                _paint_text(painter, head_x + spare, baseline, item, small, item_color, style)
                head_x += wide + HEAD_GAP
            first = False
        # 左边挂着时间 / 说话人时正文齐头排，折行居中会显得歪
        spare = (0.0 if style.align == "left" or block.head
                 else (block.text_w - _width(font, text)) / 2)
        if split >= len(text):
            _paint_text(painter, text_x + spare, baseline, text, font, color, style)
        else:                           # 后半截是还在猜的：淡色
            _paint_text(painter, text_x + spare, baseline, text[:split], font, color, style)
            _paint_text(painter, text_x + spare + _width(font, text[:split]), baseline,
                        text[split:], font, _faded(color), style)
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

    @staticmethod
    def _key(block: _Block, style: SubtitleStyle, ratio: float) -> tuple:
        rows = tuple((text, font.key(), color, split) for text, font, color, split in block.rows)
        return (rows, tuple(block.head), block.head_w, block.text_w, block.wide, block.tall,
                style, round(ratio, 3))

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
        paint_block(painter, block, QRectF(margin, margin, block.wide, block.tall), style)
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
