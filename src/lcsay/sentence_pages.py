"""一次说了好几句、一条气泡放不下时：先在原话的句末分成几段，每段单独翻译、各占一页。

先翻完再找地方断，译文和原文的停顿常常对不上，只好断在逗号；先分好再翻，每一页都是说完整的
几句，译文也准。一段里尽量多放：在放得下的范围里，断在最靠后的那个句末。
"""

from __future__ import annotations

from .paging import STOP_RE, wide

#: 同一个意思，各种文字大约要写多少字（中文算 1）。拿几百句真实记录量的
_SIZE = {"zh": 1.0, "ja": 1.35, "ko": 1.6, "": 3.3}
#: 量出来的是中位数，多留一点：估短了要重新翻一次
_MARGIN = 1.1


def _script(text: str) -> str:
    if any("\u3040" <= ch <= "\u30ff" for ch in text):
        return "ja"
    if any("\uac00" <= ch <= "\ud7a3" for ch in text):
        return "ko"
    return "zh" if any("\u4e00" <= ch <= "\u9fff" for ch in text) else ""


def growth(text: str, target: str) -> float:
    """翻成 `target` 之后，字数大约是原来的几倍。"""
    code = target.lower()[:2]
    return _MARGIN * _SIZE.get(code, _SIZE[""]) / _SIZE[_script(text)]


def sentences(text: str) -> list[str]:
    """按句末（。！？和后面有空格的英文句点）分开，标点留在前一句末尾。逗号不算。"""
    out, start = [], 0
    for match in STOP_RE.finditer(text):
        if match.start() > start:
            out.append(text[start:match.end()].strip())
            start = match.end()
    out.append(text[start:].strip())
    return [part for part in out if part]


def join(parts: list[str]) -> str:
    """接回一行：中文、日文直接接，别的文字中间空一格。"""
    out = ""
    for part in (p.strip() for p in parts):
        if part:
            glue = " " if out and not wide(out[-1]) and not wide(part[0]) else ""
            out += glue + part
    return out


def groups(text: str, room: int, unit: float, least: int = 1) -> list[str]:
    """分成几段，每段排进气泡后不超过 `room` 字。`unit`：原话一个字，气泡里大约占几个字。

    只在句末分；单独一句就放不下的自成一段。`least=2`：已知整段放不下，至少分成两段。
    """
    said = sentences(text)
    out: list[list[str]] = []
    for one in said:
        if out and len(join([*out[-1], one])) * unit <= room:
            out[-1].append(one)
        else:
            out.append([one])
    if len(out) < least and len(said) > 1:
        out = [said[:-1], said[-1:]]
    return [join(part) for part in out]
