"""气泡语言跟着对方换：听最近几句外语多半是哪一种，换了就说一声。

只在「对方换了语言」那一下给结果，不会一直纠正：用户自己把目标语言改成别的，
要等对方真的换了一种语言（或者换了房间）才会再动。
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

from . import langguess
from .settings import LANG_NAMES
from .zhconv import base_lang

# 在一万多句真实的扬声器记录上比过：每场固定选最合适的一种，对得上的句子有七成；这样跟着换
# 是九成一。只看 4 句里的 3 句准确率一样，但来回换的次数多一半
LOOK = 5                    # 看最近这么多句外语
NEED = 4                    # 其中至少这么多句是同一种，才算数；两种人数相当时不来回换
FRESH_S = 180.0             # 更早的不算：人可能已经走了
#: 太短的句子识别模型常认错语言（「嗯」「OK」），不拿来判断：外文至少几个词，中日韩至少几个字
MIN_WORDS, MIN_CJK = 3, 4
_BY_SHAPE = ("ja", "ko", "zh", "en")        # 识别后端没说是什么语言时，靠字形能认的几种


def spoken(text: str, heard: str = "") -> str:
    """这句是什么语言（设置里的语言代码）；太短或拿不准是空串。"""
    counts = langguess.script_counts(text)
    words = counts.get("latin", 0) + counts.get("cyrillic", 0)
    dense = counts.get("han", 0) + counts.get("kana", 0) + counts.get("hangul", 0)
    # 泰语、阿拉伯语这些字形表里没有的文字：也按字数算够不够长
    other = sum(1 for ch in text if ch.isalpha()) - sum(counts.values())
    if dense < MIN_CJK and other < MIN_CJK and (not words or len(text.split()) < MIN_WORDS):
        return ""
    if not heard:
        return next((code for code in _BY_SHAPE if langguess.already(text, code)), "")
    code = base_lang(heard)
    if code == "yue":
        return "zh"                             # 只用来判断对方看不看得懂中文
    # 模型说的和字形对不上（写的是汉字却说是英语）就不信；字形认不了的语言（泰语……）信模型
    known = code in LANG_NAMES
    return code if known and (langguess.matches(text, code) or not (words or dense)) else ""


class LangFollower:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._recent: deque[tuple[float, str]] = deque(maxlen=LOOK)
        self._place = ""
        self._now = ""

    def reset(self) -> None:
        self._recent.clear()
        self._now = ""

    def hear(self, text: str, heard: str, mine: str, place: str = "") -> str:
        """对方又说了一句。换了语言就返回新的那种，否则空串。

        `mine` 是我自己的语言：说我的语言的人不用翻，不算数。`place` 是在哪个房间，换了重新听。
        """
        if place != self._place:
            self._place = place
            self.reset()
        lang = spoken(text, heard)
        if not lang or lang == base_lang(mine):
            return ""
        now = self._clock()
        self._recent.append((now, lang))
        same = sum(1 for at, code in self._recent if code == lang and now - at <= FRESH_S)
        if same < NEED or lang == self._now:
            return ""
        self._now = lang
        return lang
