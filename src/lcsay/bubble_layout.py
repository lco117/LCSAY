"""气泡长什么样：一个模板说了算。

用户手写过的（`bubble_template`）照原样用；没写过的由按钮和开关拼出来：
发什么 × 中间怎么隔 × 带哪些读音。输入框里显示的、预览排的、实际发出去的是同一个模板。
换行写成字面的 ``\\n``。
"""

from __future__ import annotations

from .zhconv import base_lang

#: 译文读音的变量；原话的读音是同名加 `original_` 前缀
READINGS = ("pinyin_reading", "romanized_reading", "hiragana_reading")
ORIGINAL = "original_"


def content_of(s: object) -> str:
    """现在选的是哪个「发什么」按钮。"""
    if not getattr(s, "translate_enabled", True):
        return "original"
    if not getattr(s, "show_source", True):
        return "translation"
    return "source_first" if getattr(s, "source_first", False) else "both"


def reading_name(s: object, lang: str, pinyin: bool, japanese: bool) -> str:
    """这种语言开着读音的话用哪个变量；不用就是空串。"""
    lang = base_lang(str(lang or ""))
    if lang == "zh" and pinyin:
        return "pinyin_reading"
    if lang == "ja" and japanese:
        kana = str(getattr(s, "ja_reading", "romaji")) == "kana"
        return "hiragana_reading" if kana else "romanized_reading"
    return ""


def languages(s: object) -> list[str]:
    """气泡里发的几种译文语言。"""
    second = str(getattr(s, "second_target", "") or "")
    return [str(getattr(s, "target_lang", "") or ""), *([second] if second else [])]


def separator_field(two: bool) -> str:
    """「中间怎么隔」单种、两种译文各记各的（默认直接接着 / 换行）。"""
    return "bubble_two_separator" if two else "bubble_separator"


def preset(s: object, content: str = "", separator: str | None = None,
           translations: list[str] | None = None, spoken: str | None = None,
           reading_separator: str | None = None) -> str:
    """按钮和开关拼出来的模板。语言不给就按设置的（预览会给自己选的）。

    译文和原文先用「中间怎么隔」接好，读音按「读音怎么隔」排在它们后面。
    """
    content = content or content_of(s)
    translations = languages(s) if translations is None else translations
    if separator is None:
        two = len(translations) > 1 and content != "original"
        separator = getattr(s, separator_field(two), "\\n" if two else "")
    sep = str(separator)
    gap = str(getattr(s, "bubble_reading_separator", "\\n")
              if reading_separator is None else reading_separator)
    spoken = str(getattr(s, "source_lang", "") if spoken is None else spoken)

    translated: list[str] = []
    readings: list[str] = []
    for index, lang in enumerate(translations[:2], 1):
        translated.append("{translation%d}" % index)                    # noqa: UP031
        name = reading_name(s, lang, bool(getattr(s, "pinyin_enabled", False)),
                            bool(getattr(s, "ja_bubble_enabled", False)))
        if name:
            readings.append("{" + name + "}")
    mine: list[str] = []
    for lang in (["zh", "ja"] if spoken in ("", "auto") else [spoken]):
        name = reading_name(s, lang, bool(getattr(s, "pinyin_source_enabled", False)),
                            bool(getattr(s, "ja_bubble_source_enabled", False)))
        if name:
            mine.append("{" + ORIGINAL + name + "}")

    if content == "original":
        body, readings = "{original}", mine
    elif content == "translation":
        body = sep.join(translated)
    elif content == "source_first":
        body, readings = sep.join(["{original}", "(" + sep.join(translated) + ")"]), mine + readings
    else:
        body, readings = sep.join([*translated, "({original})"]), readings + mine
    return gap.join([body, *readings])


def effective(s: object) -> str:
    """实际拿来排气泡的模板。"""
    return str(getattr(s, "bubble_template", "") or "") or preset(s)
