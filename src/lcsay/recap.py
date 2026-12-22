"""一段时间的聊天回顾：说了多少、几点聊得多、去过哪些世界、说得最多的一句。

只读会话历史，只出数字和短文字；画成图片在 `ui/recap_card.py`。导入进来的会话不算。
"""

from __future__ import annotations

import time
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from .history_insights import _OWN, script_lang
from .history_store import HistoryStore

#: 「说得最多的一句」：去掉标点后多长才算一句，至少说过几次
PHRASE_CHARS = (2, 24)
PHRASE_TIMES = 3

RANGES = ("month", "year", "all")


@dataclass(frozen=True)
class Recap:
    span: str                                   # month / year / all
    first: str = ""                             # 有记录的第一天、最后一天（YYYY-MM-DD）
    last: str = ""
    said: int = 0
    heard: int = 0
    chars: int = 0                              # 我说的字数（原文）
    days: int = 0
    sessions: int = 0
    hours: tuple[int, ...] = field(default=(0,) * 24)
    best_day: str = ""
    best_day_lines: int = 0
    worlds: tuple[tuple[str, int], ...] = ()
    world_count: int = 0
    people: tuple[tuple[str, int], ...] = ()
    heard_langs: tuple[tuple[str, int], ...] = ()
    phrase: str = ""
    phrase_count: int = 0

    @property
    def empty(self) -> bool:
        return not (self.said or self.heard)

    @property
    def peak_hour(self) -> int:
        return max(range(24), key=lambda hour: self.hours[hour])


def since_of(span: str, now: float | None = None) -> float:
    """这个范围从什么时候开始（本地时间）；`all` 是 0。"""
    today = datetime.fromtimestamp(time.time() if now is None else now)
    if span == "month":
        return datetime(today.year, today.month, 1).timestamp()
    if span == "year":
        return datetime(today.year, 1, 1).timestamp()
    return 0.0


def bare(text: str) -> str:
    """去掉标点、空白和大小写：「好的！」「好的」算同一句。"""
    return "".join(ch for ch in text.lower() if unicodedata.category(ch)[0] in "LN")


def top_phrase(texts: Iterable[str]) -> tuple[str, int]:
    """重复最多的一句和次数；一样多取长的。没有说过几遍的句子就是空的。"""
    counts: Counter[str] = Counter()
    looks: dict[str, Counter[str]] = {}
    low, high = PHRASE_CHARS
    for text in texts:
        key = bare(text)
        if low <= len(key) <= high:
            counts[key] += 1
            looks.setdefault(key, Counter())[text.strip(" 。.，,、！!？?…~～")] += 1
    if not counts:
        return "", 0
    best = max(counts, key=lambda key: (counts[key], len(key), key))
    if counts[best] < PHRASE_TIMES:
        return "", 0
    return looks[best].most_common(1)[0][0], counts[best]


def collect(store: HistoryStore, span: str = "all", now: float | None = None,
            top: int = 5) -> Recap:
    """可能要扫很多行，放后台线程里调。"""
    since = since_of(span, now)
    rows = store._rows(
        "SELECT l.ts, l.channel, l.src, l.session, p.name AS person "
        "FROM lines l JOIN sessions s ON s.id=l.session LEFT JOIN people p ON p.id=l.person "
        f"WHERE {_OWN} AND l.channel IN ('mic','speaker') AND l.ts>=?", (since,))
    if not rows:
        return Recap(span)
    hours = [0] * 24
    days: Counter[str] = Counter()
    people: Counter[str] = Counter()
    langs: Counter[str] = Counter()
    mine: list[str] = []
    for row in rows:
        when = time.localtime(row["ts"])
        hours[when.tm_hour] += 1
        days[time.strftime("%Y-%m-%d", when)] += 1
        if row["channel"] == "mic":
            mine.append(row["src"])
            continue
        code = script_lang(row["src"])
        if code:
            langs[code] += 1
        if row["person"]:
            people[row["person"]] += 1
    sids = list(dict.fromkeys(row["session"] for row in rows))
    worlds = _worlds(store, sids, since)
    phrase, times = top_phrase(mine)
    best = max(days, key=lambda day: (days[day], day))
    return Recap(
        span=span, first=min(days), last=max(days), said=len(mine),
        heard=len(rows) - len(mine), chars=sum(len(bare(text)) for text in mine),
        days=len(days), sessions=len(sids), hours=tuple(hours),
        best_day=best, best_day_lines=days[best],
        worlds=tuple((name, n) for name, n in worlds.most_common(top) if n),
        world_count=len(worlds), people=tuple(people.most_common(top)),
        heard_langs=tuple(langs.most_common(top)), phrase=phrase, phrase_count=times)


def _worlds(store: HistoryStore, sids: list[str], since: float) -> Counter[str]:
    """世界名 → 在里面聊了几句。只路过、没说话的也留着（算去过）。"""
    out: Counter[str] = Counter()
    for parts in store.world_segments_many(sids).values():
        for part in parts:
            if part["end"] >= since:
                out[part["world"]] += part["lines"]
    return out
