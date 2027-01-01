"""字幕怎么「动」：桌面窗口和 VR 画面共用，两边的手感一致。

- 每一句有自己的位置，目标位置变了就按时间常数滑过去，不是一帧跳过去；
- 实时那一句（边说边改）说话期间只许变高不许变矮，定稿后才放开，
  否则折行数一来回变，上面的字幕就跟着一伸一缩；
- 新的一句等上一句让开位置才显出来：上一句还在往上滑，直接画出来两句字会叠在一起；
- 走掉的一句很快淡出，不是一下子没了。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF

from .subtitle_paint import GAP, Entry, SubtitleStyle, _blocks, layout

EASE_S = 0.09                  # 滑到位的时间常数：越小越跟手，越大越柔
SNAP = 0.4                     # 离目标这么近（像素）就直接到位
#: 一步最多按这么久算。换了内容的第一帧要重画描边的字，常要几十毫秒，全算进下一步的话
#: 一步就跨过去大半（日志里一帧移了 45～75 像素），看着就是跳
STEP_S = 1 / 30
FADE_S = 0.16                  # 走掉的一句多久淡完


class SubtitleMotion:
    def __init__(self) -> None:
        #: 每一块现在在哪（左边、离画布底边的距离）。键是句子的 uid
        self.cur: dict[int, QPointF] = {}
        self.targets: list = []             # [(块, 目标矩形)]，顺序同 entries
        self.floors: dict[int, tuple[float, float]] = {}
        #: 正在淡出的：键 → [块, 位置, 还剩几成]
        self.leaving: dict[int, list] = {}
        #: 刚来、还在等上一句让开位置的
        self.fresh: set[int] = set()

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
        before = {block.key: (block, rect) for block, rect in self.shown() if block.key}
        self.targets = layout(entries, width, bottom, style, self.floors, field)
        keep = set()
        for block, rect in self.targets:
            keep.add(block.key)
            if block.key and block.key not in self.cur:
                self.fresh.add(block.key)
            if block.key not in self.cur or not block.key:
                self.cur[block.key] = QPointF(rect.left(), rect.top() - bottom)
        self.cur = {k: v for k, v in self.cur.items() if k in keep}
        self._bottom = bottom
        self.fresh &= keep
        if not self.targets:                    # 整块字幕收起来：窗口马上要藏，没有机会慢慢淡
            self.leaving = {}
            return
        for key in keep:
            self.leaving.pop(key, None)         # 又回来了
        for key, (block, rect) in before.items():
            if key not in keep:
                self.leaving[key] = [block, rect, 1.0]

    _bottom = 0.0

    def _goal(self, rect: QRectF) -> QPointF:
        return QPointF(rect.left(), rect.top() - self._bottom)

    def moving(self) -> bool:
        if self.leaving:
            return True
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
        dt = min(STEP_S, max(0.0, dt))
        k = 1.0 - math.exp(-dt / EASE_S)
        for block, rect in self.targets:
            cur = self.cur.get(block.key) if block.key else None
            if cur is None:
                continue
            goal = self._goal(rect)
            near = abs(cur.x() - goal.x()) < SNAP and abs(cur.y() - goal.y()) < SNAP
            self.cur[block.key] = goal if near else QPointF(
                cur.x() + (goal.x() - cur.x()) * k, cur.y() + (goal.y() - cur.y()) * k)
        for key, ghost in list(self.leaving.items()):
            ghost[2] -= dt / FADE_S
            if ghost[2] <= 0:
                del self.leaving[key]
        moving = self.moving()
        if not moving:
            self.fresh.clear()
        return moving

    def shown(self) -> list[tuple]:
        """[(块, 现在该画的矩形)]。"""
        out = []
        for block, rect in self.targets:
            cur = self.cur.get(block.key) if block.key else None
            out.append((block, rect if cur is None else
                        QRectF(cur.x(), self._bottom + cur.y(), rect.width(), rect.height())))
        return out

    def drawn(self) -> list[tuple]:
        """[(块, 矩形, 不透明度)]：这一帧要画的全部，走掉的在最底下。"""
        shown = self.shown()
        out = []
        for block, rect, left in self.leaving.values():
            # 下面的往上滑会顶到它：跟着一起往上让，两句字不叠
            tops = [r.top() for _b, r in shown if r.bottom() > rect.top()
                    and r.left() < rect.right() and rect.left() < r.right()]
            lift = min([0.0, *(top - GAP - rect.bottom() for top in tops)])
            out.append((block, rect.translated(0.0, lift), left))
        above: list[QRectF] = []
        for block, rect in shown:
            clear = 1.0
            if block.key in self.fresh:
                hidden = max((rect.intersected(old).height() for old in above), default=0.0)
                clear -= min(1.0, hidden / max(1.0, rect.height()))
            out.append((block, rect, clear * clear))
            above.append(rect)
        return out
