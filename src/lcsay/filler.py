"""一句话是不是只有「嗯」「哦」「哈哈」「uh」这种语气词。

一万多句真实的扬声器记录里有 8% 是这种，一半紧跟在正经话后面，把它从字幕上顶走。
「对」「好」「不」「Yes」「OK」是在回答，不算；带问号的（「啊？」「어?」）是没听清，也不算。
"""

from __future__ import annotations

import re

_CHINESE = "嗯哦啊哎呃唉诶欸呀哈呵嘿嘻噢喔唔哇哼咳哟呦"
_KOREAN = "어음아오와헤하흐으응"
#: 日语的假名单个看分不出来（「あお」是蓝色），按整个词认
_JAPANESE = (r"(?:う[んー]+)+|ん+ー*|あ[あぁー]*っ?|お[おぉー]*っ?|わ[わぁー]*っ?|え[えぇー]*っ?と?"
             r"|へえ*ー*|は{2,}|ふ{2,}")
_LATIN = (r"u+h+|u+m+|h+m+|m+|m+h+m+|a+h+|o+h+|e+h+|e+r+m*|h+u+h+|w+o+w+|a+w+|o+o+h+"
          r"|h+a+h*|(?:h+[ae]+){2,}h*")
_WORD = re.compile(r"[a-z]+|[぀-ヿ]+|\w")
_ONLY = re.compile(rf"(?:{_LATIN}|{_JAPANESE}|[{_CHINESE}]|[{_KOREAN}])$")


def only_filler(text: str) -> bool:
    if not text or "?" in text or "？" in text:
        return False
    words = _WORD.findall(text.casefold())
    return bool(words) and all(_ONLY.match(word) for word in words)
