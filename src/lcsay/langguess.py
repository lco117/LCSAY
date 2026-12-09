"""按文字本身粗判一句话是不是某种语言：只看用的是什么文字，不做真正的语种识别。

学习模式用它：我说的这句话和朗读用的语言是同一种，就不用再念一遍。
拉丁字母的语言（英、德、西、法……）彼此分不开，只能分出「是拉丁字母」；
目标是英语时再要求几乎没有带音标的字母，免得把西班牙语当成英语。
"""

from __future__ import annotations

#: 一种文字要占到字母总数的这个比例才算「这句话是它」
DOMINANT = 0.7

_LATIN_FAMILY = frozenset({"en", "de", "es", "fr", "it", "pt", "nl", "sv", "da", "no", "nb",
                           "pl", "cs", "tr", "id", "ms", "vi", "fi", "hu", "ro"})
_CYRILLIC_FAMILY = frozenset({"ru", "uk", "bg", "sr", "be"})


def _script(ch: str) -> str:
    code = ord(ch)
    if 0x3040 <= code <= 0x30FF or 0x31F0 <= code <= 0x31FF:
        return "kana"
    if 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF:
        return "hangul"
    if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF:
        return "han"
    if 0x0400 <= code <= 0x04FF:
        return "cyrillic"
    if ch.isalpha() and code < 0x0250:
        return "latin"
    return ""


def script_counts(text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ch in text or "":
        kind = _script(ch)
        if kind:
            counts[kind] = counts.get(kind, 0) + 1
    return counts


def matches(text: str, lang: str) -> bool:
    """`text` 看上去是不是 `lang`（设置里的语言代码，如 en、zh-Hant、ja）。"""
    counts = script_counts(text)
    total = sum(counts.values())
    if not total:
        return False
    base = (lang or "").split("-")[0].lower()
    if base in ("zh", "yue"):
        # 带假名的是日语，不算中文
        return not counts.get("kana") and counts.get("han", 0) / total >= DOMINANT
    if base == "ja":
        japanese = counts.get("kana", 0) + counts.get("han", 0)
        return bool(counts.get("kana")) and japanese / total >= DOMINANT
    if base == "ko":
        return counts.get("hangul", 0) / total >= DOMINANT
    if base in _CYRILLIC_FAMILY:
        return counts.get("cyrillic", 0) / total >= DOMINANT
    if base in _LATIN_FAMILY:
        latin = counts.get("latin", 0)
        if latin / total < DOMINANT:
            return False
        if base == "en":                        # 英语几乎没有带音标的字母
            plain = sum(1 for ch in text if ch.isascii() and ch.isalpha())
            return plain / latin >= 0.98
        return True
    return False
