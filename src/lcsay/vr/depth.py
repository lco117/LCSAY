"""用左右眼两张画面的错位，算出文字所在那面墙离多远、朝哪。纯 numpy，不碰 OpenVR。

约定同 `frame.EyeShot`：眼睛本地系 +x 右、+y 上、-z 前；画面里一点的方向写成正切
(tx, ty)，空间点 = z · (tx, ty, -1)。两眼平行时，同一点在两张图上的水平正切差是
`瞳距 / z`；平面上 1/z 是 (tx, ty) 的一次函数：`1/z = a·tx + b·ty + c`。
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

#: 比对前先缩成几分之一：快一个量级，远近照样够准
SHRINK = 2
#: 比对用的小块宽度（缩小后的像素）和至少要有的明暗起伏
TILE = 48
#: 一段文字最多比这么几块，够定出平面了
TILES_PER_BOX = 4
MIN_CONTRAST = 8.0
#: 两眼的小块至少要像到这个程度（归一化互相关）
MIN_SCORE = 0.6
#: 认得出的最近距离（米）
NEAREST_M = 0.35
#: 一次框选最多分成几面墙
MAX_PLANES = 4
#: 一点离平面差这么多（1/米）以内算在这面墙上；约合比对时错开一个像素
ON_PLANE = 0.045
#: 找墙面时最多试这么多对文字
MAX_PAIRS = 120
Plane = tuple[float, float, float]
Sample = tuple[float, float, float]


def gray(bgr: np.ndarray) -> np.ndarray:
    return bgr[..., :3].astype(np.float32) @ np.array((0.11, 0.59, 0.30), np.float32)


def shrink(image: np.ndarray, factor: int) -> np.ndarray:
    rows, cols = (n // factor * factor for n in image.shape[:2])
    blocks = image[:rows, :cols].reshape(rows // factor, factor, cols // factor, factor)
    return blocks.mean(axis=(1, 3))


def align_right(right: np.ndarray, left_tan: Sequence[float], right_tan: Sequence[float],
                width: int, height: int) -> np.ndarray:
    """把右眼画面搬到左眼的像素网格上：同一列同一行 = 同一个方向（无穷远处正好重合）。"""
    ll, lr, lt, lb = left_tan
    rl, rr, rt, rb = right_tan
    rows, cols = right.shape[:2]
    tx = ll + (np.arange(width) + 0.5) / width * (lr - ll)
    ty = lt + (np.arange(height) + 0.5) / height * (lb - lt)
    xi = np.clip(((tx - rl) / (rr - rl) * cols).astype(int), 0, cols - 1)
    yi = np.clip(((ty - rt) / (rb - rt) * rows).astype(int), 0, rows - 1)
    return right[yi[:, None], xi[None, :]]


def match_shift(left: np.ndarray, right: np.ndarray, x0: int, y0: int, x1: int, y1: int,
                search: int) -> float | None:
    """左图这一小块在（对齐过的）右图里往左挪了几个像素；认不准返回 None。"""
    tile = left[y0:y1, x0:x1]
    if tile.size == 0 or tile.std() < MIN_CONTRAST:
        return None
    lo, hi = max(0, x0 - search), min(right.shape[1], x1 + 3)
    strip = right[y0:y1, lo:hi]
    if strip.shape[1] < tile.shape[1]:
        return None
    windows = np.lib.stride_tricks.sliding_window_view(strip, tile.shape[1], axis=1)
    windows = windows.transpose(1, 0, 2)                    # (候选位置, 行, 列)
    centered = windows - windows.mean(axis=(1, 2), keepdims=True)
    target = tile - tile.mean()
    norms = np.sqrt((centered ** 2).sum(axis=(1, 2)) * (target ** 2).sum())
    scores = (centered * target).sum(axis=(1, 2)) / np.maximum(norms, 1e-6)
    best = int(np.argmax(scores))
    if scores[best] < MIN_SCORE or best == 0 or best == len(scores) - 1:
        return None                                         # 不像，或顶在搜索范围边上
    before, here, after = (float(scores[best + d]) for d in (-1, 0, 1))
    bend = before - 2 * here + after
    fine = 0.0 if abs(bend) < 1e-9 else 0.5 * (before - after) / bend
    return x0 - (lo + best + fine)


def sample_depths(left: np.ndarray, right: np.ndarray, tangents: Sequence[float],
                  boxes: Sequence[tuple[int, int, int, int]], baseline: float
                  ) -> list[Sample]:
    """同 `sample_boxes`，不分是哪个框的。"""
    return [one for found in sample_boxes(left, right, tangents, boxes, baseline)
            for one in found]


def sample_boxes(left: np.ndarray, right: np.ndarray, tangents: Sequence[float],
                 boxes: Sequence[tuple[int, int, int, int]], baseline: float
                 ) -> list[list[Sample]]:
    """在每个文字框里切几小块去右图找，每个框返回一串 (tx, ty, 1/z)。

    `left` 是左眼灰度图，`right` 是 `align_right` 过的右眼灰度图，框是左图像素 (x0,y0,x1,y1)。
    """
    left, right = shrink(left, SHRINK), shrink(right, SHRINK)
    boxes = [(x0 // SHRINK, y0 // SHRINK, x1 // SHRINK, y1 // SHRINK) for x0, y0, x1, y1 in boxes]
    height, width = left.shape[:2]
    lft, rgt, top, bottom = tangents
    per_px = (rgt - lft) / width
    search = int(baseline / NEAREST_M / per_px) + 2
    every: list[list[Sample]] = []
    for bx0, by0, bx1, by1 in boxes:
        found: list[Sample] = []
        every.append(found)
        pad = max(2, (by1 - by0) // 8)
        y0, y1 = max(0, by0 - pad), min(height, by1 + pad)
        span = bx1 - bx0
        count = min(TILES_PER_BOX, max(1, round(span / TILE)))
        for i in range(count):
            offset = (span - TILE) * i // (count - 1) if count > 1 else 0
            x0 = max(0, bx0 + max(0, offset))
            x1 = min(width, bx1, x0 + (TILE if count > 1 else span))
            if x1 - x0 < 8 or y1 - y0 < 4:
                continue
            shift = match_shift(left, right, x0, y0, x1, y1, search)
            if shift is None:
                continue
            inv = shift * per_px / baseline
            if inv < 0:
                inv = 0.0
            tx = lft + (x0 + x1) / 2 / width * (rgt - lft)
            ty = -(top + (y0 + y1) / 2 / height * (bottom - top))
            found.append((float(tx), float(ty), float(inv)))
    return every


def fit_plane(samples: Sequence[tuple[float, float, float]]) -> Plane | None:
    """从 (tx, ty, 1/z) 里拟合平面系数；个别认错的点丢掉。样本太少返回 None。"""
    if len(samples) < 2:
        return None
    data = np.array(samples, np.float64)
    keep = np.abs(data[:, 2] - np.median(data[:, 2]))
    keep = keep <= max(0.15, 4 * float(np.median(keep)))        # 先扔离谱的
    data = data[keep]
    if len(data) < 2:
        return None
    for _ in range(3):
        # 点太挤的方向定不出斜度：那一维当它正对着人
        use_x = len(data) >= 3 and float(np.ptp(data[:, 0])) > 0.08
        use_y = len(data) >= 4 and float(np.ptp(data[:, 1])) > 0.08
        columns = [np.ones(len(data))]
        if use_x:
            columns.append(data[:, 0])
        if use_y:
            columns.append(data[:, 1])
        basis = np.stack(columns, axis=1)
        solved = np.linalg.lstsq(basis, data[:, 2], rcond=None)[0]
        error = np.abs(basis @ solved - data[:, 2])
        good = error <= max(0.01, 3 * float(np.median(error)))
        if good.all() or good.sum() < 3:
            break
        data = data[good]
    c = float(solved[0])
    a = float(solved[1]) if use_x else 0.0
    b = float(solved[2]) if use_x and use_y else (float(solved[1]) if use_y else 0.0)
    return a, b, c


def _off(plane: Plane, samples: Sequence[Sample]) -> float:
    """这个框离平面差多少（1/米）：取偏大的那一档，框自己是平的、平面却是斜的也看得出来。"""
    data = np.array(samples, np.float64)
    a, b, c = plane
    error = np.sort(np.abs(a * data[:, 0] + b * data[:, 1] + c - data[:, 2]))
    return float(error[(3 * len(error) - 1) // 4])      # 四小块里容得下一块认错的


def split_planes(sampled: Sequence[Sequence[Sample]], centers: Sequence[tuple[float, float]]
                 ) -> tuple[list[Plane], list[int]]:
    """把各段文字按所在的墙分组：（墙面, 每段属于第几面）。一面都定不出时返回空表。

    `sampled` 是 `sample_boxes` 的结果，`centers` 是每段在画面里的中心。能用一面墙说通就
    只用一面；说不通时每次挑包住文字最多的那面。没比对上的文字跟着离它最近的那段走。
    """
    planes: list[Plane] = []
    owner = [-1] * len(sampled)
    left = [i for i, samples in enumerate(sampled) if samples]
    while len(left) and len(planes) < MAX_PLANES:
        whole = fit_plane([one for i in left for one in sampled[i]])
        best: tuple[Plane, list[int]] | None = None
        if whole is not None and all(_off(whole, sampled[i]) <= ON_PLANE for i in left):
            best = whole, list(left)
        else:
            pairs = [(i, j) for n, i in enumerate(left) for j in left[n:]]
            score = (0, 0.0)
            for i, j in pairs[::max(1, math.ceil(len(pairs) / MAX_PAIRS))]:
                plane = fit_plane([*sampled[i], *(sampled[j] if j != i else ())])
                if plane is None:
                    continue
                offs = {k: _off(plane, sampled[k]) for k in left}
                members = [k for k in left if offs[k] <= ON_PLANE]
                found = (len(members), -sum(offs[k] for k in members))
                if members and found > score:
                    score, best = found, (plane, members)
        if best is None:
            break
        plane, members = best
        again = fit_plane([one for i in members for one in sampled[i]])
        if again is not None and all(_off(again, sampled[i]) <= ON_PLANE for i in members):
            plane = again
        for i in members:
            owner[i] = len(planes)
        planes.append(plane)
        left = [i for i in left if owner[i] < 0]
    if not planes:
        return [], owner
    known = [i for i, index in enumerate(owner) if index >= 0]
    for i, index in enumerate(list(owner)):
        if index < 0:
            near = min(known, key=lambda k: math.dist(centers[i], centers[k]))
            owner[i] = owner[near]
    return planes, owner
