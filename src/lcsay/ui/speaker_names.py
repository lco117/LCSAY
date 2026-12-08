"""人物在界面上怎么称呼、用什么颜色：扬声器窗口和会话历史页共用一份。"""

from __future__ import annotations

from ..i18n import tr
from ..speakers import color_for

ME_COLOR = "#4da3ff"
UNKNOWN_COLOR = "#6b7885"


def person_name(name: str, number: int) -> str:
    """起过名字用名字，否则「声音 N」。"""
    return name or tr("声音 {n}", n=number)


def label_of(data: dict) -> str:
    """认人事件里要挂的标签；一句里有几个人就用「、」连起来。"""
    people = [data, *(data.get("also") or [])]
    return "、".join(person_name(str(p.get("name") or ""), int(p.get("number") or 0))
                    for p in people)


def person_color(number: int) -> str:
    return color_for(number) if number else UNKNOWN_COLOR
