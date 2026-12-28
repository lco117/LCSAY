"""一句话放不进一条气泡时，从哪儿翻页。

先算最少要几页，再在这个页数里挑最自然的断法：最好断在一句说完的地方，其次逗号，再次空格，
实在没有才从中间断开。几份内容（两种译文，或者译文和原文）在差不多的位置一起断，
每一页上放的都是同一段话。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from itertools import pairwise

#: 断在这种地方有多别扭
STOP, CLAUSE, SPACE, SOFT, HARD = 0.0, 3.0, 9.0, 14.0, 25.0
#: 最长的那一份断得好不好，比别的几份更要紧
LEAD = 1.5
#: 几份内容断的位置错开整整一份那么远，算多别扭
DRIFT = 60.0
#: 某一页上缺了其中一份
MISSING = 30.0
#: 一页少于这么多字就太碎了；每少一个字扣这么多
SHORT, SHORT_COST = 25, 0.6
#: 一样自然时，前面的页尽量多放：最后一页空位多，下一句能接在后面
SPARE_COST = 0.02
#: 这么多字里都没有标点和空格，才考虑从中间断；外文单词、网址要更长才行
RUN, WORD_RUN = 12, 30
#: 从中间断时，每隔这么多字看一处
STEP = 6

_CLOSERS = "」』”’\"'）)】]》"
_AFTER = rf"[{re.escape(_CLOSERS)}]*\s*"
#: 英文的点后面要有空格才算说完：小数、网址里的不算，「Mr.」这类缩写也不算
_STOP = re.compile(
    rf"(?:[。！？!?\n]+|(?<=\w\w)(?<!\bMr)(?<!\bMs)(?<!\bMrs)(?<!\bDr)"
    rf"\.(?=[{re.escape(_CLOSERS)}]*\s)){_AFTER}")
_CLAUSE = re.compile(
    rf"(?:[，、；：…—–]+|\.{{2,}}|[,;:](?=[{re.escape(_CLOSERS)}]*\s)){_AFTER}")
_SPACE = re.compile(r"\s+")
#: 不能放在一页开头的字（长音、小写假名、标点）
_NO_START = frozenset("ーっゃゅょぁぃぅぇぉッャュョァィゥェォ々〜~%％" + "、。，．！？；：…,.!?;:"
                      + _CLOSERS)
_JOINER = "\u200d"


def _hiragana(ch: str) -> bool:
    return "\u3041" <= ch <= "\u309f"


def _wide(ch: str) -> bool:
    """中文、日文这类不用空格的文字（韩文用空格，不算）。"""
    return "\u2e80" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff" or "\uff00" <= ch <= "\uffef"


def _gap(text: str, start: int, end: int) -> float:
    """断在这个空格上有多别扭。"""
    before, after = text[start - 1], text[end]
    if _wide(before) or _wide(after):
        return SOFT
    single = start < 2 or not text[start - 2].isalnum()
    alone = end + 1 >= len(text) or not text[end + 1].isalnum()
    if single and alone and before.isupper() and after.isupper():
        return HARD                             # 一个字母一个字母念出来的缩写：V R C
    return SPACE


def _inside(text: str, start: int, end: int) -> dict[int, float]:
    """`start` 到 `end` 之间没有标点也没有空格：从中间断的话断在哪儿。"""
    found: dict[int, float] = {}
    if end - start <= RUN:
        return found
    for at in range(start + 2, end - 1):
        before, after = text[at - 1], text[at]
        if (after in _NO_START or _JOINER in (before, after)
                or unicodedata.category(after)[0] == "M" or unicodedata.category(after) == "Sk"):
            continue
        if _hiragana(before) and _wide(after) and not _hiragana(after):
            found[at] = SOFT                    # 假名后面换成汉字、片假名：多半是下一个词
        elif (at - start) % STEP == 0:
            if _wide(before) or _wide(after):
                found[at] = HARD
            elif end - start > WORD_RUN:
                found[at] = 2 * HARD
    return found


def breaks(text: str) -> list[tuple[int, float]]:
    """能断的位置（断在它前面）和各有多别扭，从前往后排；开头和结尾也在里面。"""
    found: dict[int, float] = {}
    for pattern, cost in ((_STOP, STOP), (_CLAUSE, CLAUSE), (_SPACE, SPACE)):
        for match in pattern.finditer(text):
            start, end = match.span()
            if start and end < len(text):
                price = cost if cost < SPACE else _gap(text, start, end)
                found[end] = min(price, found.get(end, price))
    for start, end in pairwise([0, *sorted(found), len(text)]):
        found.update(_inside(text, start, end))
    found[0] = found[len(text)] = STOP
    return sorted(found.items())


def _beside(cuts: list[tuple[int, float]], share: float) -> tuple[int, float]:
    """别的那份说到 `share`（0~1）时，断在哪儿最合适。"""
    size = cuts[-1][0]
    if not size:
        return 0, STOP
    at, cost = min(cuts[1:-1] or cuts, key=lambda c: c[1] + DRIFT * abs(c[0] / size - share))
    return at, cost + DRIFT * abs(at / size - share)


def plan(parts: list[str], render: Callable[[list[str]], str], fits: Callable[[str, int], bool],
         limit: int, first: int = 0) -> tuple[list[list[str]], float] | None:
    """把几份内容一起分到几页上。

    返回（每一页上各份的那一段，断得最别扭的一处有多别扭）；怎么分都放不下时返回 None。
    `render` 把一页上的几段排成气泡里的字；`first` 是第一页只能放多少字，0 = 和别的页一样。
    """
    cuts = [breaks(part) for part in parts]
    lead = max(range(len(parts)), key=lambda k: len(parts[k]))
    size = len(parts[lead])
    if not size:
        return None
    spots: list[list[int]] = []
    prices: list[float] = []
    for at, cost in cuts[lead]:
        spot, price = [], cost * LEAD
        for k, part in enumerate(parts):
            if k == lead or at in (0, size):
                spot.append(at if k == lead else len(part) if at else 0)
                continue
            beside, extra = _beside(cuts[k], at / size)
            spot.append(beside)
            price += extra
        spots.append(spot)
        prices.append(price)

    last = len(spots) - 1
    #: 到每个断点为止最好的走法：(几页, 有多别扭, 上一个断点)
    best: dict[int, tuple[int, float, int]] = {0: (0, 0.0, -1)}
    for i in range(last):
        if i not in best:
            continue
        cap = first if first and i == 0 else limit
        for j in range(i + 1, last + 1):
            page = [part[a:b] for part, a, b in zip(parts, spots[i], spots[j], strict=True)]
            text = render(page)
            if len(text) > cap + SHORT:
                break                           # 再往后只会更长
            if not fits(text, cap):
                continue
            cost = best[i][1] + prices[j] + SHORT_COST * max(0, SHORT - len(text))
            cost += MISSING * sum(not piece.strip() and bool(part.strip())
                                  for piece, part in zip(page, parts, strict=True))
            if j < last:
                cost += SPARE_COST * (cap - len(text))
            if j not in best or (best[i][0] + 1, cost) < best[j][:2]:
                best[j] = (best[i][0] + 1, cost, i)
    if last not in best:
        return None
    path = [last]
    while path[-1]:
        path.append(best[path[-1]][2])
    path.reverse()
    pages = [[part[a:b] for part, a, b in zip(parts, spots[i], spots[j], strict=True)]
             for i, j in pairwise(path)]
    return pages, max((cuts[lead][at][1] for at in path[1:-1]), default=STOP)
