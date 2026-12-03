"""简繁转换（OpenCC，台湾正体 + 台湾用词）。

识别模型只出「中文」，不区分简繁；翻译模型被要求出繁体时质量和字形都不稳。
所以两处都在本地转：识别结果按通道的源语言转，译文向模型要简体、拿回来再转。
"""

from __future__ import annotations

import re
import threading

HANT = "zh-Hant"
#: 假名与谚文：出现就说明这段不是中文，里面的汉字不能按中文规则改
_NOT_CHINESE = re.compile(r"[぀-ヿㇰ-ㇿｦ-ﾝᄀ-ᇿ가-힣]")

_lock = threading.Lock()
_converters: dict[str, object] = {}


def _convert(config: str, text: str) -> str:
    if not text:
        return text
    with _lock:                               # 首次用到才加载词典（约 0.1 s）
        converter = _converters.get(config)
        if converter is None:
            import opencc

            converter = _converters[config] = opencc.OpenCC(config)
        return converter.convert(text)        # type: ignore[attr-defined]


def to_traditional(text: str) -> str:
    return _convert("s2twp", text)


def to_simplified(text: str) -> str:
    return _convert("t2s", text)


def base_lang(code: str) -> str:
    """`zh-Hant` → `zh`；其它代码原样返回。"""
    return "zh" if code == HANT else code


def has_kana_or_hangul(text: str) -> bool:
    return bool(_NOT_CHINESE.search(text or ""))


def for_recognized(text: str, source_lang: str) -> str:
    """识别出来的原文：这一路的源语言选了繁体才转；`auto` 不猜。"""
    if source_lang != HANT or has_kana_or_hangul(text):
        return text
    return to_traditional(text)


def for_translated(text: str, target_lang: str) -> str:
    """要给人看的中文：按目标是简是繁整理字形。"""
    if has_kana_or_hangul(text):
        return text
    if target_lang == HANT:
        return to_traditional(text)
    return to_simplified(text) if target_lang == "zh" else text
