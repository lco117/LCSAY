"""给录像配字幕：录像那段时间里说过的话，会话历史里都有，按时间对上，做成 .srt。

只排字幕条，不碰录像文件。一句话很长时按句末标点拆成几条，时间按字数分；几个人同时说话时
并成一条，免得字幕在剪辑软件里互相压住。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .export import srt_stamp
from .langguess import already

#: 旧版本记的时间平均晚这么多（拿两段真实录像里的 131 句对过：中位数 1.4 和 0.8 秒）
OLD_LAG_S = 1.0
MIN_S, MAX_S = 1.0, 8.0         # 一条字幕最少 / 最多停多久（话本身更长的不截）
LINGER_S = 0.6                  # 说完再留一会儿
UNITS_PER_S = 9.0               # 看字的速度：每秒这么多个全角字
MERGE_S = 0.7                   # 前一条剩不到这么久就被下一条顶掉的，并成一条
MAX_ROWS = 5                    # 并出来的一条最多几行
PIECE_S = 1.4                   # 拆开后每条至少这么久
ROW_UNITS = 26.0                # 一行最多几个全角字宽
_END = re.compile(r"(?<=[。！？!?…])\s*(?=\S)|(?<=\.)\s+(?=\S)")

#: 字幕里放什么：双语 / 只要我的语言 / 只要对方的语言
BOTH, MINE, THEIRS = "both", "mine", "theirs"
#: 能从文字本身认准的语言
_KNOWN = ("zh", "ja", "ko", "en", "ru")


@dataclass
class Cue:
    start: float                # 从录像开头算起的秒数
    stop: float
    text: str


def units(text: str) -> float:
    return sum(1.0 if ord(ch) >= 0x1100 else 0.5 for ch in text)


def wrap(text: str, width: float = ROW_UNITS) -> str:
    """太长的折行：中日文随处可断，别的在空格处断。"""
    rows: list[str] = []
    row = ""
    for word in re.findall(r"[ᄀ-￿]|[^\sᄀ-￿]+|\s+", " ".join(text.split())):
        if row and units(row + word.rstrip()) > width and word not in "，。、！？：；）」』”…":
            rows.append(row.rstrip())
            row = ""
        row += word if row else word.lstrip()
    return "\n".join([*rows, row.rstrip()] if row.strip() else rows)


def _pieces(text: str, count: int) -> list[str]:
    """按句末标点切成 `count` 段，每段字数尽量匀；句子不够多时返回空表。"""
    parts = [p for p in _END.split(text.strip()) if p.strip()]
    if count < 2 or len(parts) < count:
        return []
    whole = sum(map(units, parts))
    out, held, done = [], "", 0.0
    for index, part in enumerate(parts):
        held = f"{held} {part}" if held and units(part[:1]) < 1 else held + part
        done += units(part)
        left = len(parts) - index - 1
        need = count - len(out) - 1
        if need and (done >= whole * (len(out) + 1) / count or left == need):
            out.append(held)
            held = ""
    return [*out, held]


def _split(first: str, second: str, seconds: float) -> list[tuple[str, str]]:
    """一长句拆成几条：原文、译文按同样的份数切。"""
    count = int(seconds / PIECE_S)
    for text in (first, second):
        if text:
            count = min(count, len([p for p in _END.split(text.strip()) if p.strip()]))
    if count < 2:
        return [(first, second)]
    left, right = _pieces(first, count), _pieces(second, count)
    return list(zip(left or [""] * count, right or [""] * count, strict=True))


def _same_language(src: str, dst: str) -> bool:
    """旧版本会把中文再「翻」成中文（「你知道。」→「你知道吗？」）：两行几乎一样，留一行就行。"""
    if [ch for ch in src.casefold() if ch.isalnum()] == [ch for ch in dst.casefold()
                                                         if ch.isalnum()]:
        return True
    return any(already(src, lang) and already(dst, lang) for lang in _KNOWN)


def _said(line: dict, show: str) -> tuple[str, str]:
    """这一句要放的两行：(我的语言, 对方的语言)，不要的是空串。"""
    src, dst = str(line["src"] or "").strip(), str(line["dst"] or "").strip()
    if not dst or _same_language(src, dst):
        return src, ""
    mine, theirs = (src, dst) if line["channel"] == "mic" else (dst, src)
    if show == BOTH:
        return mine, theirs
    return (mine if show == MINE else theirs), ""


def cues(lines: Sequence[dict], start: float, seconds: float, show: str = BOTH,
         who: Callable[[dict], str] | None = None, dated_since: float = 0.0,
         nudge: float = 0.0) -> list[Cue]:
    """`lines` 是历史里的句子，`start` 是开录的时刻；`who` 给出说话人（空串 = 不标）；
    `nudge` 整体挪几秒（正数推后）。"""
    out: list[Cue] = []
    for line in lines:
        first, second = _said(line, show)
        if not first:
            continue
        span = max(0.0, float(line["seconds"] or 0.0))
        at = float(line["ts"]) - start + nudge
        if span and float(line["ts"]) < dated_since:
            at -= OLD_LAG_S
        name = who(line) if who is not None else ""
        parts = _split(first, second, span)
        whole = sum(units(a or b) for a, b in parts) or 1.0
        for index, (a, b) in enumerate(parts):
            share = span * units(a or b) / whole
            text = "\n".join(wrap(t) for t in (a, b) if t)
            if name and index == 0:
                text = f"{name}：{text}"
            read = min(MAX_S, max(MIN_S, units(a) / UNITS_PER_S, units(b) / UNITS_PER_S))
            hold = share if index + 1 < len(parts) else max(share + LINGER_S, read)
            out.append(Cue(at, at + hold, text))
            at += share
    out = [Cue(max(0.0, c.start), min(seconds, c.stop), c.text)
           for c in sorted(out, key=lambda c: c.start) if c.stop > 0.2 and c.start < seconds - 0.2]
    return _apart(out)


def _apart(found: list[Cue]) -> list[Cue]:
    """互相不重叠：下一条来了上一条就收；刚出来就要被顶掉的，两条并成一条。"""
    out: list[Cue] = []
    for cue in found:
        if out:
            last = out[-1]
            both = f"{last.text}\n{cue.text}"
            if cue.start - last.start < MERGE_S:
                if both.count("\n") < MAX_ROWS:
                    last.text, last.stop = both, max(last.stop, cue.stop)
                    continue
                cue.start = last.start + MERGE_S            # 已经够高了：晚一点再出
                cue.stop = max(cue.stop, cue.start + MIN_S)
            last.stop = min(last.stop, cue.start)
        out.append(cue)
    return out


def to_srt(found: Sequence[Cue]) -> str:
    return "\n".join(f"{number}\n{srt_stamp(cue.start)} --> {srt_stamp(cue.stop)}\n{cue.text}\n"
                     for number, cue in enumerate(found, 1))
