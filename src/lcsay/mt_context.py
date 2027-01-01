"""翻译时带上前几句：让模型知道「它」「那个」指什么、省掉的主语是谁。

按「之前的问答」给模型看：上一句原文、上一句译文，再问这一句。写进系统提示词的办法试过，
模型会把前文也一起翻出来。只带同一条声道、同一个引擎和目标语言刚翻过的句子。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Hashable, Sequence
from difflib import SequenceMatcher

Pair = tuple[str, str]                  # (原文, 译文)

KEEP = 3                                # 最多带几句
MAX_CHARS = 240                         # 原文加起来不超过这么多字符，免得拖慢本机模型
FRESH_S = 60.0                          # 隔了这么久，多半已经换了话题


class Recent:
    """每条声道最近翻好的几句。`mark` 是说话的先后（两路并发，翻好的先后可能反过来）。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._said: dict[Hashable, list[tuple[tuple[int, float], float, Pair]]] = {}

    def add(self, key: Hashable, mark: tuple[int, float], src: str, dst: str) -> None:
        if not dst.strip() or src.strip() == dst.strip():
            return                      # 原样照抄的带过去，等于教模型别翻
        now = self._clock()
        with self._lock:
            # 换过语言、风格、引擎的那几份过期就扔，不会越攒越多
            for other in [k for k, rows in self._said.items() if now - rows[-1][1] > FRESH_S]:
                del self._said[other]
            rows = [row for row in self._said.get(key, []) if row[0] != mark]
            rows.append((mark, now, (src.strip(), dst.strip())))
            self._said[key] = sorted(rows, key=lambda row: row[0])[-KEEP - 2:]

    def before(self, key: Hashable, mark: tuple[int, float] | None = None) -> tuple[Pair, ...]:
        """这一句之前刚说过的，旧的在前。`mark` 不给就是到现在为止的全部。"""
        now = self._clock()
        with self._lock:
            rows = [pair for at, when, pair in self._said.get(key, [])
                    if now - when <= FRESH_S and (mark is None or at < mark)]
        out: list[Pair] = []
        room = MAX_CHARS
        for pair in reversed(rows[-KEEP:]):
            room -= len(pair[0])
            if room < 0:
                break
            out.insert(0, pair)
        return tuple(out)


def plain_reply(text: str) -> bool:
    """「嗯」「好的」「Yeah.」这种应声：放在哪儿都是同一个意思，翻过一次就能一直用。"""
    letters = [ch for ch in text if ch.isalnum()]
    if all(ch.isascii() for ch in letters):
        return len(text.split()) <= 1
    return len(letters) <= 2


def _alike(a: str, b: str) -> float:
    return SequenceMatcher(None, a.casefold(), b.casefold(), autojunk=False).ratio()


def copied(src: str, dst: str, before: Sequence[Pair]) -> bool:
    """译文是不是把前面某一句的译文抄了一遍（原文并不像）。

    「嗯」「好的」这种短句译文撞上很正常，不算；原文明显长得多还撞上才算。
    """
    return any(
        (len(dst) >= 8 or len(src) > 3 * len(old_src))
        and _alike(dst, old_dst) > 0.8 and _alike(src, old_src) < 0.5
        for old_src, old_dst in before)
