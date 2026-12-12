"""自己定的规则：原话或译文里出现某段文字，就替换、追加、换成固定内容或整句不发。

纯文字匹配（英文不分大小写），不经过模型，只管麦克风这一路。
顺序：先按列表从上到下处理看「原话」的规则，翻译完再按从上到下处理看「译文」的。
每条存成一个字典：`{"where": "src"|"dst", "find": 文字, "action": 动作, "text": 内容}`。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple

SRC, DST = "src", "dst"
REPLACE, APPEND, FIXED, SKIP = "replace", "append", "fixed", "skip"
WHERE = (SRC, DST)
ACTIONS = (REPLACE, APPEND, FIXED, SKIP)

FIND_MAX = 60
TEXT_MAX = 200
RULES_MAX = 100


class Rule(NamedTuple):
    where: str = SRC
    find: str = ""
    action: str = REPLACE
    text: str = ""


def clean(items: object) -> list[Rule]:
    """配置里读来的东西整理成规则；还没填完的（匹配文字为空）也留着，只是不起作用。"""
    rules: list[Rule] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        where, action = item.get("where"), item.get("action")
        rules.append(Rule(where if where in WHERE else SRC,
                          str(item.get("find") or "")[:FIND_MAX],
                          action if action in ACTIONS else REPLACE,
                          str(item.get("text") or "")[:TEXT_MAX]))
    return rules[:RULES_MAX]


def dump(rules: Iterable[Rule]) -> list[dict]:
    return [rule._asdict() for rule in rules]


def _pattern(rule: Rule) -> re.Pattern[str]:
    return re.compile(re.escape(rule.find), re.IGNORECASE)


def _replace(text: str, rule: Rule) -> str:
    return _pattern(rule).sub(lambda _m: rule.text, text)


@dataclass(frozen=True)
class Plan:
    """看完原话之后定下的事；`finish()` 再套到译文上。"""

    src: str                             # 送去翻译、也显示出来的原话
    rules: tuple[Rule, ...] = ()         # 看译文的那些
    skip: bool = False
    fixed: str | None = None             # 不为 None：不翻译，直接发这段
    tail: str = ""

    def finish(self, dst: str) -> str | None:
        """处理译文；None = 这句不发。"""
        if self.skip:
            return None
        if self.fixed is not None:
            return self.fixed + self.tail or None
        for rule in self.rules:
            if not _pattern(rule).search(dst):
                continue
            if rule.action == SKIP:
                return None
            if rule.action == REPLACE:
                dst = _replace(dst, rule)
            elif rule.action == APPEND:
                dst += rule.text
            else:
                dst = rule.text
        return (dst + self.tail).strip() or None


def plan(rules: Iterable[Rule], src: str) -> Plan:
    rules = [rule for rule in rules if rule.find]
    after = tuple(rule for rule in rules if rule.where == DST)
    fixed: str | None = None
    tail = ""
    for rule in rules:
        if rule.where != SRC or not _pattern(rule).search(src):
            continue
        if rule.action == SKIP:
            return Plan(src, skip=True)
        if rule.action == REPLACE:
            src = _replace(src, rule).strip()
        elif rule.action == APPEND:
            tail += rule.text
        else:
            fixed = rule.text
    return Plan(src, after, skip=not src and fixed is None, fixed=fixed, tail=tail)
