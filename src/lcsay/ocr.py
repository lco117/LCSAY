"""图像文字识别：PP-OCRv6（检测 + 识别两个 ONNX）。

为什么是两个模型：检测只回答"文字在哪里"（输出一张概率图），识别只回答
"这一行是什么字"（输入 48 像素高的单行图，输出字符序列）。缺一个都出不了字。

为什么不用 cv2 / scipy 做后处理：项目里没有这两个依赖，而我们需要的东西很少。
检测的后处理以**行投影 + 词块投影**为主：游戏与软件界面几乎都是水平排布的
文字，投影法又快又稳（numpy 一次 reduce），还能天然把同一行里的多个词块分开
送识别。多栏文本会被切成多块，但每块单独识别、最后按坐标排序，结果依然正确。

投影法对歪着的行无效（外框大半是空的，分数不过线，歪 2 度就开始丢字），所以先按
连通域把明显倾斜的行挑出来（`tilted_boxes`），沿它自己的方向取图、转正再识别。

字符表：18708 个字符从模型的 `inference.yml` 里取（见 `ocr_models.py`）。
CTC 的类别数是 18710 = 1 个 blank + 18708 个字符 + 1 个空格，所以索引映射是
`0 -> blank`、`1..18708 -> 字典[i-1]`、`18709 -> 空格`。
"""

from __future__ import annotations

import logging
import math
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .screen import diff_ratio, grab, thumb_gray

log = logging.getLogger("ocr")

DET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
DET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
REC_HEIGHT = 48

# 折行合并的几何阈值，单位都是「框高」。检测框紧贴字形，高度只有字号的一半左右：
# 1.2~1.4 倍行距的两行，中心距实测是框高的 1.9~3.5 倍。
WRAP_PITCH = 3.6         # 上下两行中心距上限
WRAP_HEIGHT_RATIO = 1.5   # 两行框高相差上限（倍）
WRAP_ALIGN = 1.5          # 左边缘或中线的偏差上限
WRAP_MIN_WIDTH = 12.0     # 上一行至少这么宽才可能是「写满了换行」；菜单项达不到
WRAP_PREV_RATIO = 0.75    # 上一行不能明显短于下一行
# 倾斜行的判定。水平文字一条都不该命中，它们照旧走投影法。
TILT_MIN_DEG = 1.0
TILT_MAX_DEG = 45.0
TILT_ELONGATION = 2.5     # 长至少是厚的几倍：太短的块量不准角度
TILT_DRIFT = 0.5          # 首尾高低差超过半个行厚，投影法才会出问题
TILT_FILL = 0.6           # 沿倾斜方向量的外框要填得满：两行粘成的一团不算
SENTENCE_END = "。！？.!?…"
CLOSERS = "」』）)】\"'”’ "
#: 几行的歪斜角度相差不超过这么多度，拼成一段后才算「整段是斜的」
QUAD_SPREAD_DEG = 5.0
Point = tuple[float, float]
Quad = tuple[Point, Point, Point, Point]        # 左上、右上、右下、左下（顺着文字看）


@dataclass
class Box:
    """一个文字块（原图坐标，右下不含）。"""

    left: int
    top: int
    right: int
    bottom: int
    score: float = 0.0
    #: 倾斜行才有：上面四个数是「转正之后」的位置（排序、拼行用），
    #: `shown` 是它在原图上实际占的外框。
    shown: Box | None = None
    #: 斜着的文字在原图上真正的四个角；只有 `shown` 那个框上才有
    quad: Quad | None = None

    @property
    def outline(self) -> Box:
        return self.shown or self

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def area(self) -> int:
        return max(0, self.width) * max(0, self.height)


@dataclass
class OcrResult:
    text: str
    boxes: list[Box] = field(default_factory=list)
    #: 拼好的每一段和它在图上的位置（VR 框选要把译文贴回去）
    blocks: list[tuple[Box, str]] = field(default_factory=list)
    #: 没并成行的每一小块（同一行的两块名牌要分得开）
    pieces: list[tuple[Box, str]] = field(default_factory=list)
    det_ms: float = 0.0
    rec_ms: float = 0.0

    @property
    def total_ms(self) -> float:
        return self.det_ms + self.rec_ms


def _runs(flags: np.ndarray, max_gap: int = 0, min_len: int = 1) -> list[tuple[int, int]]:
    """把布尔数组里的 True 段找出来，允许最多 max_gap 的空隙（把字间距连起来）。"""
    index = np.flatnonzero(flags)
    if index.size == 0:
        return []
    runs: list[tuple[int, int]] = []
    start = int(index[0])
    prev = start
    for value in index[1:]:
        pos = int(value)
        if pos - prev - 1 > max_gap:
            if prev + 1 - start >= min_len:
                runs.append((start, prev + 1))
            start = pos
        prev = pos
    if prev + 1 - start >= min_len:
        runs.append((start, prev + 1))
    return runs


def segment_boxes(prob: np.ndarray, thresh: float = 0.2, box_thresh: float = 0.45,
                  min_height: int = 6, min_width: int = 3, max_gap: int = 6,
                  scale: float = 1.0) -> list[Box]:
    """概率图 → 文字块。`scale` 是 det 输入相对原图的放大倍数（1/等比缩放）。"""
    mask = prob > thresh
    if not mask.any():
        return []
    boxes: list[Box] = []
    for top, bottom in _runs(mask.any(axis=1), max_gap=1, min_len=min_height):
        band = mask[top:bottom]
        for left, right in _runs(band.any(axis=0), max_gap=max_gap, min_len=min_width):
            if right - left < min_width or bottom - top < min_height:
                continue
            score = float(prob[top:bottom, left:right].mean())
            if score < box_thresh:
                continue
            boxes.append(Box(
                left=round(left / scale), top=round(top / scale),
                right=round(right / scale), bottom=round(bottom / scale),
                score=round(score, 3)))
    return boxes


@dataclass
class TiltedBox:
    """一行歪着的文字（原图坐标）。角度为正表示往右下斜。"""

    cx: float
    cy: float
    length: float
    thickness: float
    angle: float            # 弧度
    score: float = 0.0

    def layout(self, width: int, height: int) -> Box:
        """绕画面中心转正后的框，平行的几行转完仍然上下对齐；`shown` 是原图外框。"""
        cos, sin = math.cos(self.angle), math.sin(self.angle)
        dx, dy = self.cx - width / 2.0, self.cy - height / 2.0
        x = width / 2.0 + dx * cos + dy * sin
        y = height / 2.0 - dx * sin + dy * cos
        half_w = (self.length * abs(cos) + self.thickness * abs(sin)) / 2.0
        half_h = (self.length * abs(sin) + self.thickness * abs(cos)) / 2.0
        shown = Box(max(0, round(self.cx - half_w)), max(0, round(self.cy - half_h)),
                    min(width, round(self.cx + half_w)), min(height, round(self.cy + half_h)),
                    self.score, quad=oriented_quad([self._corners()], self.angle))
        return Box(round(x - self.length / 2), round(y - self.thickness / 2),
                   round(x + self.length / 2), round(y + self.thickness / 2),
                   self.score, shown)

    def _corners(self) -> Quad:
        cos, sin = math.cos(self.angle), math.sin(self.angle)
        a, b = self.length / 2, self.thickness / 2

        def at(along: float, across: float) -> Point:
            return (self.cx + along * cos - across * sin, self.cy + along * sin + across * cos)

        return at(-a, -b), at(a, -b), at(a, b), at(-a, b)

    def crop(self, frame: np.ndarray, ratio: float = 0.5, pad: int = 2) -> np.ndarray:
        """沿文字方向双线性取样出一张转正的单行图。外扩量和水平框一致。"""
        grow = self.length * self.thickness * ratio / (2 * (self.length + self.thickness)) + pad
        out_w = max(1, round(self.length + 2 * grow))
        out_h = max(1, round(self.thickness + 2 * grow))
        along = np.arange(out_w, dtype=np.float32) - (out_w - 1) / 2.0
        across = (np.arange(out_h, dtype=np.float32) - (out_h - 1) / 2.0)[:, None]
        cos, sin = math.cos(self.angle), math.sin(self.angle)
        height, width = frame.shape[:2]
        x = np.clip(self.cx + along * cos - across * sin, 0, width - 1)
        y = np.clip(self.cy + along * sin + across * cos, 0, height - 1)
        x0, y0 = x.astype(np.int32), y.astype(np.int32)
        x1, y1 = np.minimum(x0 + 1, width - 1), np.minimum(y0 + 1, height - 1)
        fx, fy = (x - x0)[..., None], (y - y0)[..., None]
        top = frame[y0, x0] * (1 - fx) + frame[y0, x1] * fx
        bottom = frame[y1, x0] * (1 - fx) + frame[y1, x1] * fx
        return (top * (1 - fy) + bottom * fy + 0.5).astype(np.uint8)


def oriented_quad(quads: list[Quad], angle: float) -> Quad:
    """沿 `angle` 方向把这些四边形一起框住的长方形的四个角。"""
    cos, sin = math.cos(angle), math.sin(angle)
    points = [point for quad in quads for point in quad]
    along = [x * cos + y * sin for x, y in points]
    across = [y * cos - x * sin for x, y in points]

    def at(s: float, t: float) -> Point:
        return s * cos - t * sin, s * sin + t * cos

    left, right, top, bottom = min(along), max(along), min(across), max(across)
    return at(left, top), at(right, top), at(right, bottom), at(left, bottom)


def _union_quad(boxes: list[Box]) -> Quad | None:
    """几行斜字拼成一段后的四个角；都是平的、或歪得不一样时返回 None。"""
    if not any(box.quad for box in boxes):
        return None
    quads: list[Quad] = [box.quad or ((box.left, box.top), (box.right, box.top),
                                      (box.right, box.bottom), (box.left, box.bottom))
                         for box in boxes]
    angles = [math.atan2(b[1] - a[1], b[0] - a[0]) for a, b, _c, _d in quads]
    if math.degrees(max(angles) - min(angles)) > QUAD_SPREAD_DEG:
        return None
    return oriented_quad(quads, sum(angles) / len(angles))


def _components(mask: np.ndarray) -> list[list[tuple[int, int, int]]]:
    """八连通域，每个域是一串 (行, 起, 止)。按行程做并查集，不用 scipy。"""
    parent: list[int] = []
    runs: list[tuple[int, int, int]] = []

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    width = mask.shape[1]
    lit = np.flatnonzero(mask)              # 亮的点很少，只碰它们比整张图求差快得多
    first = np.ones(lit.size, dtype=bool)
    first[1:] = (np.diff(lit) > 1) | (lit[1:] % width == 0)
    head = np.flatnonzero(first)
    begins, stops = lit[head], lit[np.append(head[1:], lit.size)[:head.size] - 1]
    rows, starts, ends = begins // width, begins % width, stops % width + 1
    above: list[int] = []
    current: list[int] = []
    row = -1
    for y, left, right in zip(rows.tolist(), starts.tolist(), ends.tolist(), strict=True):
        if y != row:
            above = current if y == row + 1 else []
            current = []
            row = y
        index = len(runs)
        runs.append((y, left, right))
        parent.append(index)
        for other in above:
            if runs[other][1] <= right and left <= runs[other][2]:
                parent[root(other)] = root(index)
        current.append(index)
    groups: dict[int, list[tuple[int, int, int]]] = {}
    for index, run in enumerate(runs):
        groups.setdefault(root(index), []).append(run)
    return list(groups.values())


def tilted_boxes(prob: np.ndarray, thresh: float = 0.2, box_thresh: float = 0.45,
                 min_height: int = 6, scale: tuple[float, float] = (1.0, 1.0),
                 ) -> tuple[list[TiltedBox], np.ndarray]:
    """挑出明显倾斜的行。返回 (这些行, 去掉它们之后的概率图)。

    `scale` 是 det 输入相对原图的 (横, 纵) 缩放倍数。
    """
    found: list[TiltedBox] = []
    rest = prob
    sx, sy = scale
    for runs in _components(prob > thresh):
        count = sum(right - left for _y, left, right in runs)
        if count < min_height * min_height * TILT_ELONGATION:
            continue
        ys = np.concatenate([np.full(right - left, y) for y, left, right in runs])
        xs = np.concatenate([np.arange(left, right) for _y, left, right in runs])
        x, y = (xs + 0.5) / sx, (ys + 0.5) / sy
        mx, my = x.mean(), y.mean()
        dx, dy = x - mx, y - my
        angle = 0.5 * math.atan2(2 * float((dx * dy).mean()),
                                 float((dx * dx).mean() - (dy * dy).mean()))
        if not TILT_MIN_DEG <= abs(math.degrees(angle)) <= TILT_MAX_DEG:
            continue
        cos, sin = math.cos(angle), math.sin(angle)
        along, across = dx * cos + dy * sin, dy * cos - dx * sin
        first, last = float(np.min(along)), float(np.max(along))
        low, high = float(np.min(across)), float(np.max(across))
        length = last - first + 1 / sx
        thickness = high - low + 1 / sy
        if (thickness * sy < min_height or length < thickness * TILT_ELONGATION
                or length * abs(sin) < thickness * TILT_DRIFT
                or count / (sx * sy) < length * thickness * TILT_FILL):
            continue
        score = float(prob[ys, xs].mean())
        if rest is prob:
            rest = prob.copy()
        rest[ys, xs] = 0.0              # 分数不够的也要拿掉，免得投影法切出碎框
        if score < box_thresh:
            continue
        middle, off = (first + last) / 2, (low + high) / 2
        found.append(TiltedBox(float(mx + middle * cos - off * sin),
                               float(my + middle * sin + off * cos),
                               length, thickness, angle, round(score, 3)))
    return found, rest


def unclip(box: Box, ratio: float = 1.4, limit_w: int = 0, limit_h: int = 0) -> Box:
    """DB 的 unclip：按面积/周长算一个朝外的偏移量（文字框通常比字形紧一点）。"""
    if box.width <= 0 or box.height <= 0:
        return box
    perimeter = 2 * (box.width + box.height)
    if perimeter <= 0:
        return box
    distance = box.area * ratio / perimeter
    left = round(box.left - distance)
    top = round(box.top - distance)
    right = round(box.right + distance)
    bottom = round(box.bottom + distance)
    if limit_w:
        left, right = max(0, left), min(limit_w, right)
    if limit_h:
        top, bottom = max(0, top), min(limit_h, bottom)
    return Box(left, top, right, bottom, box.score)


def ctc_decode(logits: np.ndarray, charset: list[str], blank: int = 0) -> tuple[str, float]:
    """CTC 贪心解码：去重、去 blank、映射字符表。返回 (文本, 平均置信度)。"""
    if logits.ndim == 3:
        logits = logits[0]
    if logits.size == 0:
        return "", 0.0
    index = logits.argmax(axis=-1)
    if np.allclose(logits.sum(axis=-1), 1.0, atol=1e-2) and logits.min() >= 0.0:
        prob = logits                       # PP-OCR 的 ONNX 输出本身就是 softmax 之后的概率
    else:
        shifted = logits - logits.max(axis=-1, keepdims=True)    # 数值稳定性：减最大值
        exp = np.exp(shifted)
        prob = exp / exp.sum(axis=-1, keepdims=True)
    picked = prob[np.arange(index.size), index]
    chars: list[str] = []
    scores: list[float] = []
    previous = -1
    for step, value in enumerate(index):
        value = int(value)
        if value != blank and value != previous:
            if 1 <= value <= len(charset):
                chars.append(charset[value - 1])
                scores.append(float(picked[step]))
            elif value == len(charset) + 1:
                chars.append(" ")
                scores.append(float(picked[step]))
        previous = value
    return "".join(chars).strip(), (float(np.mean(scores)) if scores else 0.0)


def det_input(frame: np.ndarray, limit_side: int = 960) -> tuple[np.ndarray, float]:
    """检测模型输入：归一化 + CHW，尺寸取 32 的倍数。返回 (输入, 缩放倍数)。"""
    height, width = frame.shape[:2]
    longest = max(height, width)
    ratio = 1.0 if longest <= limit_side else limit_side / float(longest)
    target_h = max(32, round(height * ratio / 32) * 32)
    target_w = max(32, round(width * ratio / 32) * 32)
    ratio_h = target_h / float(height)
    ratio_w = target_w / float(width)
    rows = np.clip((np.arange(target_h) / ratio_h).astype(np.int32), 0, height - 1)
    cols = np.clip((np.arange(target_w) / ratio_w).astype(np.int32), 0, width - 1)
    resized = frame[rows][:, cols].astype(np.float32) / 255.0
    resized = (resized - DET_MEAN) / DET_STD            # BGR 顺序，与训练时一致
    chw = np.transpose(resized, (2, 0, 1))[None, ...]
    return np.ascontiguousarray(chw, dtype=np.float32), min(ratio_h, ratio_w)


def rec_input(crop: np.ndarray) -> np.ndarray:
    """识别模型输入：高 48、宽按比例（上限 3200），归一化到 [-1, 1]。"""
    height, width = crop.shape[:2]
    if height <= 0 or width <= 0:
        return np.zeros((1, 3, REC_HEIGHT, 16), dtype=np.float32)
    target_w = max(16, round(width * REC_HEIGHT / height))
    target_w = min(3200, target_w)
    rows = np.clip((np.arange(REC_HEIGHT) * height / REC_HEIGHT).astype(np.int32), 0, height - 1)
    cols = np.clip((np.arange(target_w) * width / target_w).astype(np.int32), 0, width - 1)
    resized = crop[rows][:, cols].astype(np.float32) / 255.0
    resized = (resized - 0.5) / 0.5
    chw = np.transpose(resized, (2, 0, 1))[None, ...]
    return np.ascontiguousarray(chw, dtype=np.float32)


def _spaced(char: str) -> bool:
    """拼接处要不要空格：汉字、假名、全角标点之间不要，西文和谚文要。"""
    code = ord(char)
    return not (0x2E80 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF
                or 0xFF00 <= code <= 0xFF9F or 0x20000 <= code <= 0x3FFFF)


def _wraps(upper: Box, text: str, lower: Box) -> bool:
    """`lower` 是不是 `upper`（内容为 `text`）写不下折下来的那一行。"""
    if upper.height <= 0 or lower.height <= 0:
        return False
    tall, short = max(upper.height, lower.height), min(upper.height, lower.height)
    height = (upper.height + lower.height) / 2.0
    pitch = (lower.top + lower.bottom - upper.top - upper.bottom) / 2.0
    off_left = abs(upper.left - lower.left)
    off_center = abs(upper.left + upper.right - lower.left - lower.right) / 2.0
    ending = text.rstrip(CLOSERS)
    return (tall <= short * WRAP_HEIGHT_RATIO
            and 0 < pitch <= height * WRAP_PITCH
            and min(off_left, off_center) <= height * WRAP_ALIGN
            and upper.width >= height * WRAP_MIN_WIDTH
            and upper.width >= lower.width * WRAP_PREV_RATIO
            and not (ending and ending[-1] in SENTENCE_END))


def join_wrapped(lines: list[tuple[Box, str]]) -> list[str]:
    """把一句话折成的几行拼回一句。`lines` 按从上到下排好，一行一个 (外框, 文字)。

    翻译是按行投递的，不拼的话半句各翻各的。宁可漏拼也别把菜单项、两条发言粘在
    一起，所以条件要全部满足才拼。
    """
    return [text for _box, text in join_blocks(lines)]


def join_blocks(lines: list[tuple[Box, str]]) -> list[tuple[Box, str]]:
    """同 `join_wrapped`，但每段带上它占的那块地方（所含各行外框的并集）。"""
    joined: list[tuple[Box, str]] = []
    previous: tuple[Box, str] | None = None
    for box, text in lines:
        if not text:
            continue
        if previous is not None and _wraps(previous[0], previous[1], box):
            area, sentence = joined[-1]
            space = " " if _spaced(sentence[-1]) and _spaced(text[0]) else ""
            joined[-1] = (_union([area, box]), sentence + space + text)
        else:
            joined.append((box, text))
        previous = (box, text)                  # 几何条件只和紧挨着的那一行比
    return joined


def _union(boxes: list[Box]) -> Box:
    """几个框的并集。有倾斜行时，原图外框另算一份并集。"""
    def around(items: list[Box]) -> Box:
        return Box(min(b.left for b in items), min(b.top for b in items),
                   max(b.right for b in items), max(b.bottom for b in items))

    whole = around(boxes)
    if any(box.shown for box in boxes):
        whole.shown = around([box.outline for box in boxes])
        whole.shown.quad = _union_quad([box.outline for box in boxes])
    return whole


#: 读一行的把握（0~1）不低于它就不再换别的模型试
ACCEPT_SCORE = 0.90
#: 一行字的字符数 / 宽高比 低于它，说明模型多半没认出多少东西（比如拿主模型读俄文只吐出一个逗号），
#: 这时的「把握」不可信，按比例打折。汉字约 0.8，西文约 3。
MIN_DENSITY = 0.35
MAIN = "main"

_RTL = ((0x0590, 0x08FF), (0xFB1D, 0xFDFF), (0xFE70, 0xFEFF))


def _is_rtl(char: str) -> bool:
    code = ord(char)
    return any(lo <= code <= hi for lo, hi in _RTL)


def visual_to_logical(text: str) -> str:
    """阿拉伯文模型按「屏幕上从左到右看到的样子」输出，翻译要的是书写顺序。

    整行倒过来，再把夹在里面的数字、拉丁字母各自倒回去。
    """
    if not any(_is_rtl(ch) for ch in text):
        return text
    flipped = text[::-1]
    out: list[str] = []
    run: list[str] = []
    for ch in flipped:
        if ch.isascii() and ch.isalnum():
            run.append(ch)
            continue
        if run:
            out.extend(reversed(run))
            run = []
        out.append(ch)
    out.extend(reversed(run))
    return "".join(out)


def adjusted_score(text: str, score: float, aspect: float) -> float:
    """把握乘上「字数够不够」：宽条里只认出两三个字符的结果不算数。"""
    count = len("".join(text.split()))
    if count == 0:
        return 0.0
    if MIN_DENSITY <= 0:
        return float(score)
    density = count / max(aspect, 0.5)
    return float(score) * min(1.0, density / MIN_DENSITY)


def default_threads() -> int:
    """ORT 默认把所有逻辑核都用上，单行小图反而被线程同步拖慢（12 线程机器上比 4 线程慢三倍多）。"""
    import os

    return max(1, min(4, (os.cpu_count() or 2) // 2))


class RecModel:
    """一个识别模型（主模型或某个语言包）。会话第一次用到时才建。"""

    def __init__(self, name: str, path: str | Path, charset, options, providers) -> None:
        self.name = name
        self.path = str(path)
        self._charset = charset              # 列表，或返回列表的函数
        self._options = options
        self._providers = providers
        self._session = None
        self._input = ""
        self.charset_list: list[str] = []

    def _load(self) -> None:
        import onnxruntime as ort

        self.charset_list = list(self._charset() if callable(self._charset) else self._charset)
        self._session = ort.InferenceSession(self.path, self._options, providers=self._providers)
        self._input = self._session.get_inputs()[0].name

    def read(self, crop: np.ndarray) -> tuple[str, float]:
        if self._session is None:
            self._load()
        logits = self._session.run(None, {self._input: rec_input(crop)})[0]
        text, score = ctc_decode(np.asarray(logits), self.charset_list)
        if self.name == "arabic":
            text = visual_to_logical(text)
        return unicodedata.normalize("NFC", text), score


class OcrEngine:
    """两个 ONNX 会话：检测找框，识别读字。线程安全用一把锁（onnx 会话可并发但没必要）。"""

    def __init__(self, det_path: str | Path, rec_path: str | Path, charset: list[str],
                 det_limit: int = 960, threads: int = 0,
                 providers: list[str] | None = None,
                 packs: dict | None = None) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, int(threads)) if threads else default_threads()
        if threads:                 # 指定了线程数 = 在后台跑：算完马上让出 CPU，别空转等活
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        # 内存池会按见过的最大画面攒着不还（实测几百 MB）；关掉后识别耗时没有差别
        options.enable_cpu_mem_arena = False
        use = providers or ["CPUExecutionProvider"]
        self._options, self._providers = options, use
        self._det = ort.InferenceSession(str(det_path), options, providers=use)
        main = RecModel(MAIN, rec_path, list(charset), options, use)
        self._recs: dict[str, RecModel] = {MAIN: main}
        # 保留主模型的字段名：旧代码和测试里直接用 `_rec` / `charset`
        self._rec = None
        self.charset = list(charset)
        self.det_limit = int(det_limit)
        self._lock = threading.Lock()
        self.load_ms = 0.0
        self._sticky = ""                    # 上一次赢的语言包：同一页的文字多半是同一种
        self.winners: dict[str, int] = {}
        self.set_packs(packs or {})

    def set_packs(self, packs: dict) -> None:
        """装好的语言包：键 -> (onnx 路径, 字符表或取字符表的函数)。新装的补上，卸掉的去掉。"""
        with self._lock:
            for key in [k for k in self._recs if k != MAIN and k not in packs]:
                del self._recs[key]
            for key, (path, charset) in packs.items():
                if key not in self._recs:
                    self._recs[key] = RecModel(key, path, charset, self._options, self._providers)

    @property
    def pack_names(self) -> list[str]:
        return [key for key in self._recs if key != MAIN]

    def read_line(self, crop: np.ndarray) -> tuple[str, float, str]:
        """读一行：主模型先读，把握够就用它；不够就换语言包试，上一行赢的包排第一。

        返回 (文字, 把握, 哪个模型)。够把握（见 ACCEPT_SCORE）就不再往下试，所以
        一屏同一种文字时，只有第一行会多试几个包，后面每行是「主模型 + 那个包」两次。
        """
        aspect = crop.shape[1] / max(1, crop.shape[0])
        tried: dict[str, tuple[str, float]] = {}

        def read(name: str) -> float:
            text, score = self._recs[name].read(crop)
            tried[name] = (text, adjusted_score(text, score, aspect))
            return tried[name][1]

        if read(MAIN) < ACCEPT_SCORE:
            order = [name for name in self._recs if name != MAIN]
            if self._sticky in order:
                order.remove(self._sticky)
                order.insert(0, self._sticky)
            for name in order:
                if read(name) >= ACCEPT_SCORE:
                    break
        name, (text, value) = max(tried.items(), key=lambda item: item[1][1])
        if name != MAIN:
            self._sticky = name
        if text:
            self.winners[name] = self.winners.get(name, 0) + 1
        return text, value, name

    def recognize(self, frame: np.ndarray, det_thresh: float = 0.2,
                  box_thresh: float = 0.45, min_score: float = 0.0,
                  want: Callable[[Box], bool] | None = None) -> OcrResult:
        """`want`：找到一行字后先问一声要不要，不要的不去认（认字比找字还费时间）。"""
        if frame is None or frame.size == 0:
            return OcrResult(text="")
        began = time.time()
        det_in, scale = det_input(frame, self.det_limit)
        height, width = frame.shape[:2]
        with self._lock:
            prob = self._det.run(None, {self._det.get_inputs()[0].name: det_in})[0]
            det_ms = (time.time() - began) * 1000.0
            prob = np.asarray(prob).reshape(prob.shape[-2], prob.shape[-1])
            tilted, level = tilted_boxes(
                prob, thresh=det_thresh, box_thresh=box_thresh,
                scale=(det_in.shape[3] / width, det_in.shape[2] / height))
            boxes = segment_boxes(level, thresh=det_thresh, box_thresh=box_thresh, scale=scale)
            slanted = [(item.layout(width, height), item) for item in tilted]
            boxes += [box for box, _line in slanted]
            if want is not None:
                boxes = [box for box in boxes if want(box.outline)]
            if not boxes:
                return OcrResult(text="", det_ms=det_ms)

            rec_began = time.time()
            pieces: list[tuple[Box, str, float]] = []
            for box in boxes:
                # 外扩 + 额外留 2 像素：投影法的框常常正好切在字形边缘，
                # 差一列像素就会把 "M" 读成 "1"（实测踩到过）。
                grown = unclip(box, ratio=0.5, limit_w=width, limit_h=height)
                pad = 2
                slant = next((item for key, item in slanted if key is box), None)
                if slant is not None:
                    crop = slant.crop(frame)
                else:
                    crop = frame[max(0, grown.top - pad):max(1, grown.bottom + pad),
                                 max(0, grown.left - pad):max(1, grown.right + pad)]
                if crop.size == 0:
                    continue
                text, score, _model = self.read_line(crop)
                # 置信度只做参考：v6 的输出在 18710 类上分布很分散，逐字概率偏低是正常的，
                # "有没有字"已经由检测框的分数判定过了，这里不再用逐字概率二次过滤。
                if text and score >= min_score:
                    pieces.append((box, text, score))
            rec_ms = (time.time() - rec_began) * 1000.0

        if not pieces:
            return OcrResult(text="", boxes=[box.outline for box in boxes],
                             det_ms=det_ms, rec_ms=rec_ms)
        pieces.sort(key=lambda item: (item[0].top, item[0].left))
        lines: list[list[tuple[Box, str]]] = []
        for box, text, _score in pieces:
            if lines:
                reference = lines[-1][0][0]
                same_line = abs(box.top - reference.top) <= max(8, reference.height // 2)
                if same_line:
                    lines[-1].append((box, text))
                    continue
            lines.append([(box, text)])
        rendered = []
        for line in lines:
            line.sort(key=lambda item: item[0].left)
            rendered.append((_union([b for b, _t in line]),
                             " ".join(text for _box, text in line)))
        blocks = [(box.outline, sentence) for box, sentence in join_blocks(rendered)]
        merged = "\n".join(sentence for _box, sentence in blocks).strip()
        return OcrResult(text=merged, boxes=[box.outline for box, _t, _s in pieces],
                         blocks=blocks, pieces=[(box.outline, t) for box, t, _s in pieces],
                         det_ms=det_ms, rec_ms=rec_ms)


class OcrWatcher(threading.Thread):
    """按 ROI 轮询抓屏，只在"画面变了且稳定了"时才送去识别。"""

    def __init__(self, engine: OcrEngine, on_text, region=None,
                 interval_ms: int = 250, change_ratio: float = 0.012,
                 stable_frames: int = 2, scale: int = 4) -> None:
        super().__init__(name="ocr-watch", daemon=True)
        self.engine = engine
        self.on_text = on_text
        self.region = region
        self.interval = max(0.05, interval_ms / 1000.0)
        self.change_ratio = float(change_ratio)
        self.stable_frames = max(1, int(stable_frames))
        self.scale = max(1, int(scale))
        self._stop = threading.Event()
        self._prev_thumb = None
        self._stable = 0
        self._last_text = ""
        self.frames = 0
        self.recognized = 0
        self.last_ms = 0.0
        self.last_error = ""

    def run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.tick()
            except Exception as exc:            # 后台线程绝不能因为一次抓屏失败就退出  # noqa: BLE001
                self.last_error = str(exc)
                log.info("OCR 轮询失败：%s", exc)

    def tick(self) -> None:
        frame = grab(self.region)
        self.frames += 1
        if frame is None:
            return
        thumb = thumb_gray(frame, self.scale)
        ratio = diff_ratio(self._prev_thumb, thumb)
        self._prev_thumb = thumb
        if ratio > self.change_ratio:
            self._stable = 0                    # 还在动（打字机 / 动画）→ 再等
            return
        self._stable += 1
        if self._stable < self.stable_frames:
            return
        self._stable = 0
        began = time.time()
        result = self.engine.recognize(frame)
        self.last_ms = (time.time() - began) * 1000.0
        text = (result.text or "").strip()
        if not text or text == self._last_text:
            return
        self._last_text = text
        self.recognized += 1
        if self.on_text is not None:
            try:
                self.on_text(text, {"ms": round(self.last_ms)})
            except Exception as exc:  # noqa: BLE001
                log.info("OCR 回调失败：%s", exc)

    def stop(self) -> None:
        self._stop.set()

    def snapshot(self) -> dict:
        return {"frames": self.frames, "recognized": self.recognized,
                "last_ms": round(self.last_ms), "error": self.last_error,
                "region": list(self.region) if self.region else None}
