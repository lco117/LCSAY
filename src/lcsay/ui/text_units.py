"""Qt 和 Python 数字符的办法不一样：Qt 按 UTF-16 数，花体字母（𝓛𝓾𝓷𝓪）、表情这类字符占两格，
Python 里都算一个。凡是把位置交给 Qt、或从 Qt 拿位置来切字符串，都要在这里换算。"""

from __future__ import annotations

_CODEC = "utf-16-le"


def to_units(text: str, index: int) -> int:
    """`text` 的第 `index` 个字，在 Qt 里是第几格。"""
    return len(text[:index].encode(_CODEC, "surrogatepass")) // 2


def to_index(text: str, units: int) -> int:
    """Qt 说的第 `units` 格，是 `text` 的第几个字。"""
    return len(text.encode(_CODEC, "surrogatepass")[:units * 2].decode(_CODEC, "surrogatepass"))
