"""复读检测：小模型偶尔会陷进循环，把同一小段一直写到 token 上限。

判断时和原文比：用户自己说「哈哈哈哈哈哈」时译文跟着重复是对的。
"""

from __future__ import annotations

import re

#: 同一小段（最长 30 字）连着出现至少这么多遍才算循环
MIN_REPEATS = 6
#: 循环部分占到全文这个比例以上才处理
MIN_COVER = 0.5

_LOOP = re.compile(r"(.{1,30}?)\1{%d,}" % (MIN_REPEATS - 1), re.DOTALL)
_TAIL = re.compile(r"(.{2,30}?)\1{2,}", re.DOTALL)
# 只压汉字和假名：数字、字母里的连写（10000、www）是内容本身
_STUTTER = re.compile(r"([぀-ヿ一-鿿])\1{3,}")


def _longest(text: str) -> tuple[int, int]:
    """最长一段循环的 (总长, 遍数)。"""
    best = (0, 0)
    for match in _LOOP.finditer(text):
        length = match.end() - match.start()
        if length > best[0]:
            best = (length, length // len(match.group(1)))
    return best


def is_degenerate(dst: str, src: str) -> bool:
    covered, times = _longest(dst)
    if covered < len(dst) * MIN_COVER:
        return False
    return _longest(src)[1] * 2 < times


def collapse(text: str) -> str:
    """把循环压成两遍。"""
    return _TAIL.sub(r"\1\1", text).strip()


def squeeze_stutter(text: str) -> str:
    """送翻译前把「啊啊啊啊啊啊」压到三个字：长串同字最容易把模型带进循环。"""
    return _STUTTER.sub(r"\1\1\1", text)
