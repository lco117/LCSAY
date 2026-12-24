"""字幕怎么「动」：桌面窗口和 VR 画面共用，两边的手感一致。

- 每一句有自己的位置，目标位置变了就按时间常数滑过去，不是一帧跳过去；
- 实时那一句（边说边改）说话期间只许变高不许变矮，定稿后才放开，
  否则折行数一来回变，上面的字幕就跟着一伸一缩。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF

from .subtitle_paint import Entry, SubtitleStyle, _blocks, layout

EASE_S = 0.09                  # 滑到位的时间常数：越小越跟手，越大越柔
SNAP = 0.4                     # 离目标这么近（像素）就直接到位


class SubtitleMotion:
    def __init__(self) -> None:
        #: 每一块现在在哪（左边、离画布底边的距离）。键是句子的 uid
        self.cur: dict[int, QPointF] = {}
        self.targets: list = []             # [(块, 目标矩形)]，顺序同 entries
        self.floors: dict[int, tuple[float, float]] = {}

    def floor_live(self, entries: list[Entry], width: int, style: SubtitleStyle) -> None:
        """记下实时句到目前为止的最大高度和宽度。"""
        alive = set()
        for entry, block in zip(entries, _blocks(entries, width, style), strict=False):
            if not entry.live:
                continue
            alive.add(entry.key)
            old = self.floors.get(entry.key, (0.0, 0.0))
            self.floors[entry.key] = (max(old[0], block.tall), max(old[1], block.text_w))
        self.floors = {k: v for k, v in self.floors.items() if k in alive}

    def content_height(self, entries: list[Entry], width: int, style: SubtitleStyle) -> int:
        blocks = layout(entries, width, 0.0, style, self.floors)
        return int(-blocks[0][1].top() + 0.999) if blocks else 0

    def retarget(self, entries: list[Entry], width: int, bottom: float,
                 style: SubtitleStyle, field: tuple[float, float] | None = None) -> None:
        """按新的内容算每一块的目标位置；新来的直接出现在它的位置上，已有的往新位置滑。"""
        self.targets = layout(entries, width, bottom, style, self.floors, field)
        keep = set()
        for block, rect in self.targets:
            keep.add(block.key)
            if block.key not in self.cur or not block.key:
                self.cur[block.key] = QPointF(rect.left(), rect.top() - bottom)
        self.cur = {k: v for k, v in self.cur.items() if k in keep}
        self._bottom = bottom

    _bottom = 0.0

    def _goal(self, rect: QRectF) -> QPointF:
        return QPointF(rect.left(), rect.top() - self._bottom)

    def moving(self) -> bool:
        for block, rect in self.targets:
            cur = self.cur.get(block.key) if block.key else None
            if cur is None:
                continue
            goal = self._goal(rect)
            if abs(cur.x() - goal.x()) > SNAP or abs(cur.y() - goal.y()) > SNAP:
                return True
        return False

    def step(self, dt: float) -> bool:
        """往前走 dt 秒；返回还在动不动。"""
        k = 1.0 - math.exp(-min(0.1, max(0.0, dt)) / EASE_S)
        for block, rect in self.targets:
            cur = self.cur.get(block.key) if block.key else None
            if cur is None:
                continue
            goal = self._goal(rect)
            near = abs(cur.x() - goal.x()) < SNAP and abs(cur.y() - goal.y()) < SNAP
            self.cur[block.key] = goal if near else QPointF(
                cur.x() + (goal.x() - cur.x()) * k, cur.y() + (goal.y() - cur.y()) * k)
        return self.moving()

    def shown(self) -> list[tuple]:
        """[(块, 现在该画的矩形)]。"""
        out = []
        for block, rect in self.targets:
            cur = self.cur.get(block.key) if block.key else None
            out.append((block, rect if cur is None else
                        QRectF(cur.x(), self._bottom + cur.y(), rect.width(), rect.height())))
        return out
