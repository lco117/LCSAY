"""日语 → 注音行：平假名或罗马字（平文式）。

读音来自 janome（见 `ja_dict`），罗马字自己转。聊天框标不了小字，所以是整句单独一行。
人名和多音词一定会读错一些，用户可以在纠正表里写 `词=かな`。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from . import ja_dict

_KANA = re.compile(r"[ぁ-ゖァ-ヺ]")
_KANJI = re.compile(r"[㐀-䶿一-鿿々]")
_KATAKANA_WORD = re.compile(r"[ァ-ヺー]+")
_TO_HIRA = str.maketrans({chr(c): chr(c - 0x60) for c in range(0x30A1, 0x30F7)})
_PUNCT = str.maketrans({"、": ",", "。": ".", "！": "!", "？": "?", "：": ":", "；": ";",
                        "（": "(", "）": ")", "「": "“", "」": "”", "『": "“", "』": "”",
                        "〜": "~", "　": " "})
_OPENING = "(“"

#: 分词器常按「数词 + 量词」拆开读错的几个
_BUILTIN = {"一人": "ひとり", "二人": "ふたり"}

_BASE = {
    "あ": "a", "い": "i", "う": "u", "え": "e", "お": "o",
    "か": "ka", "き": "ki", "く": "ku", "け": "ke", "こ": "ko",
    "が": "ga", "ぎ": "gi", "ぐ": "gu", "げ": "ge", "ご": "go",
    "さ": "sa", "し": "shi", "す": "su", "せ": "se", "そ": "so",
    "ざ": "za", "じ": "ji", "ず": "zu", "ぜ": "ze", "ぞ": "zo",
    "た": "ta", "ち": "chi", "つ": "tsu", "て": "te", "と": "to",
    "だ": "da", "ぢ": "ji", "づ": "zu", "で": "de", "ど": "do",
    "な": "na", "に": "ni", "ぬ": "nu", "ね": "ne", "の": "no",
    "は": "ha", "ひ": "hi", "ふ": "fu", "へ": "he", "ほ": "ho",
    "ば": "ba", "び": "bi", "ぶ": "bu", "べ": "be", "ぼ": "bo",
    "ぱ": "pa", "ぴ": "pi", "ぷ": "pu", "ぺ": "pe", "ぽ": "po",
    "ま": "ma", "み": "mi", "む": "mu", "め": "me", "も": "mo",
    "や": "ya", "ゆ": "yu", "よ": "yo",
    "ら": "ra", "り": "ri", "る": "ru", "れ": "re", "ろ": "ro",
    "わ": "wa", "ゐ": "i", "ゑ": "e", "を": "o", "ん": "n", "ゔ": "vu",
    "ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o",
    "ゃ": "ya", "ゅ": "yu", "ょ": "yo", "ゎ": "wa", "ゕ": "ka", "ゖ": "ke",
}
#: 外来语的两字组合
_PAIRS = {
    "ふぁ": "fa", "ふぃ": "fi", "ふぇ": "fe", "ふぉ": "fo", "てぃ": "ti", "でぃ": "di",
    "とぅ": "tu", "どぅ": "du", "しぇ": "she", "じぇ": "je", "ちぇ": "che", "うぃ": "wi",
    "うぇ": "we", "うぉ": "wo", "ゔぁ": "va", "ゔぃ": "vi", "ゔぇ": "ve", "ゔぉ": "vo",
    "つぁ": "tsa", "つぇ": "tse", "つぉ": "tso", "でゅ": "dyu",
}
for _kana, _roman in list(_BASE.items()):
    if _roman.endswith("i") and len(_roman) > 1:
        _stem = _roman[:-1]
        for _small, _vowel in (("ゃ", "a"), ("ゅ", "u"), ("ょ", "o")):
            _glide = _vowel if _stem in ("sh", "ch", "j") else "y" + _vowel
            _PAIRS[_kana + _small] = _stem + _glide


def is_japanese(text: str) -> bool:
    """有假名才算：只有汉字的句子分不清中日文。"""
    return bool(_KANA.search(text or ""))


def hiragana(text: str) -> str:
    return text.translate(_TO_HIRA)


def romaji(kana: str) -> str:
    """一串假名 → 罗马字；不认识的字符原样留着。"""
    kana = hiragana(kana)
    out: list[str] = []
    double = False
    at = 0
    while at < len(kana):
        char = kana[at]
        if char == "っ":
            double = True
            at += 1
            continue
        if char == "ー":
            if out and out[-1][-1:] in "aiueo":
                out.append(out[-1][-1])
            at += 1
            continue
        pair = _PAIRS.get(kana[at:at + 2])
        syllable = pair or _BASE.get(char, char)
        at += 2 if pair else 1
        if double and syllable[:1].isalpha() and syllable[:1] not in "aiueo":
            syllable = ("t" if syllable.startswith("ch") else syllable[0]) + syllable
        double = False
        if out and out[-1] == "n" and syllable[:1] in "aiueoy":
            out.append("'")
        out.append(syllable)
    return "".join(out)


def parse_overrides(raw: str | None) -> dict[str, str]:
    """用户纠正表，一行一条 `词=かな`；右边不是假名的行忽略。"""
    result: dict[str, str] = {}
    for line in (raw or "").replace("＝", "=").splitlines():
        word, sep, kana = line.partition("=")
        word, kana = word.strip(), kana.strip()
        if sep and word and re.fullmatch(r"[ぁ-ゖァ-ヺー]+", kana):
            result[word] = kana
    return result


#: (原文, 读音假名, 是否黏着前一个词)
Piece = tuple[str, str, bool]


def _pieces(tokens: Iterable[Any]) -> list[Piece]:
    out: list[Piece] = []
    for token in tokens:
        surface = token.surface
        major, minor = [*token.part_of_speech.split(","), ""][:2]
        reading = token.reading
        if reading in ("*", "", None):
            reading = surface
        if major == "助詞" and surface in ("は", "へ"):
            reading = {"は": "ワ", "へ": "エ"}[surface]
        elif surface in ("こんにちは", "こんばんは"):
            reading = token.phonetic
        attach = ((major == "助動詞" and surface not in ("です", "でしょ", "だ", "だろ"))
                  or minor in ("接続助詞", "接尾")
                  or (minor == "非自立" and major == "動詞" and surface[:2] in ("てる", "でる")))
        out.append((surface, reading, attach))
    return out


def _split(text: str, custom: dict[str, str], tokenizer: Any) -> list[Piece]:
    """纠正表里的词整个换掉，其余交给分词器。"""
    if not custom:
        return _pieces(tokenizer.tokenize(text))
    pattern = "|".join(re.escape(w) for w in sorted(custom, key=len, reverse=True))
    out: list[Piece] = []
    for index, chunk in enumerate(re.split(f"({pattern})", text)):
        if not chunk:
            continue
        if index % 2:
            out.append((chunk, custom[chunk], False))
        else:
            out.extend(_pieces(tokenizer.tokenize(chunk)))
    return out


def _roman_line(pieces: list[Piece]) -> str:
    groups: list[str] = []                  # 黏在一起的假名要先拼起来再转（促音跨词）
    for surface, reading, attach in pieces:
        if surface.isspace():
            continue
        if attach and groups:
            groups[-1] += reading
        else:
            groups.append(reading)
    out = ""
    glue = True
    for group in groups:
        word = romaji(group).translate(_PUNCT)
        punct = not any(c.isalnum() for c in word)
        if out and not glue and (not punct or word[:1] in _OPENING):
            out += " "
        out += word
        glue = word[-1:] in _OPENING
    return out.strip()


def _kana_line(pieces: list[Piece]) -> str:
    return "".join(
        surface if _KATAKANA_WORD.fullmatch(surface) or not _KANJI.search(surface)
        else hiragana(reading)
        for surface, reading, _attach in pieces)


def annotate(text: str, style: str = "romaji", overrides: str = "",
             tokenizer: Any = None) -> str:
    """整句注音；不是日语、词典没装、或注音和原文一样时返回空串。"""
    text = (text or "").strip()
    if not (is_japanese(text) or _KANJI.search(text)):
        return ""
    tokenizer = tokenizer or ja_dict.tokenizer()
    if tokenizer is None:
        return ""
    custom = {**_BUILTIN, **parse_overrides(overrides)}
    pieces = _split(text, custom, tokenizer)
    if style == "kana":
        line = _kana_line(pieces)
        return "" if line == text else line
    return _roman_line(pieces)
