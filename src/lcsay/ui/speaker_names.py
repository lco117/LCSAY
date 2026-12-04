"""人物在界面上怎么称呼、用什么颜色：扬声器窗口和会话历史页共用一份。"""

from __future__ import annotations

from ..i18n import tr
from ..speakers import color_for

ME_COLOR = "#4da3ff"
UNKNOWN_COLOR = "#6b7885"


def person_name(name: str, number: int) -> str:
    """起过名字用名字，否则「声音 N」。"""
    return name or tr("声音 {n}", n=number)


def person_color(number: int) -> str:
    return color_for(number) if number else UNKNOWN_COLOR
