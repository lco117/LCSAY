"""译文输出风格：在翻译提示词里多加一行，只改译文的语气，原文照旧是识别结果。

只有能听懂提示词的大模型端点用得上（见 `Settings.active_style`）。
"""

from __future__ import annotations

NO_STYLE = ""

#: id → 界面名称（中文 msgid，显示时过 tr）
STYLE_LABELS: dict[str, str] = {
    NO_STYLE: "原样",
    "tactful": "高情商",
    "catgirl": "猫娘",
    "tsundere": "傲娇",
}

#: id → 发给模型的那一行（不是界面文案，不翻译）
_STYLE_LINES: dict[str, str] = {
    "tactful": ("译文风格：高情商。可以在保留本意的前提下略改措辞，"
                "让话语句通顺、得体、让人听着舒服。"),
    "catgirl": ("译文风格：猫娘。用可爱的猫娘语气翻译，"
                "句尾加上目标语言里对应的“喵”（如日语“にゃ”、英语“nya”、韩语“냥”）。"),
    "tsundere": "译文风格：傲娇。用嘴硬心软的傲娇语气翻译，但不改变要表达的事情。",
}

_STYLE_SUFFIX = "每句仍只给一条译文，不要解释，长度尽量接近原句。"


def style_prompt(style: str) -> str:
    """要追加到系统提示词后面的内容；原样或不认识的 id 返回空串。"""
    line = _STYLE_LINES.get(style or NO_STYLE)
    return f"\n{line}{_STYLE_SUFFIX}" if line else ""
