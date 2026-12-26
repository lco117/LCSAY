"""Nemotron 的文本热词表。只对原始转写做一轮替换，不影响解码或时间戳。"""
from __future__ import annotations

import re
from functools import lru_cache

from .settings import parse_hotwords

_UNIT = re.compile(r"[A-Za-z0-9]+[+#]*|[\u3400-\u9fff]")
_HAN = re.compile(r"[\u3400-\u9fff]+")
_SEPARATOR = re.compile(r"[ \t-]*")
_NAME_BEFORE = re.compile(r"(?:你好|我叫|我是|请问|呼叫|谢谢|找|问|叫|@)[，, ]*$")
_NAME_AFTER = re.compile(r"^(?:你好|在吗|早上好|晚上好|同学|老师|[，,：:])")


@lru_cache(maxsize=4096)
def _syllable(char: str) -> str:
    from pypinyin import Style, lazy_pinyin

    return lazy_pinyin(char, style=Style.TONE3, neutral_tone_with_five=True)[0]


def _phonetic(word: str) -> str:
    """只合并几组常见英文字母组合，另有编辑距离和唯一性约束。"""
    word = word.replace("ph", "f").replace("ck", "k").replace("ea", "ee")
    return re.sub(r"([b-df-hj-np-tv-z])\1+", r"\1", word)


def _one_edit(a: str, b: str) -> bool:
    if len(a) > len(b):
        a, b = b, a
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) == 1
    if len(b) != len(a) + 1:
        return False
    i = next((j for j, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), len(a))
    return a[i:] == b[i + 1:]


def _unique(table, key, term: str) -> None:
    # 两个热词的发音或紧凑写法相同，不能靠词表顺序猜用户要哪个。
    table[key] = term if key not in table else ""


class TextHotwords:
    """录音中的一句话固定用同一个实例，切换词表从下一句生效。"""

    def __init__(self, terms=(), spans=None) -> None:
        self.terms = tuple(parse_hotwords("\n".join(terms)))
        self.spans = dict(spans or {})
        self._exact: dict[str, str] = {}
        self._english: dict[str, str] = {}
        self._chinese: dict[tuple[str, ...], str] = {}
        self._prefixes: set[str] = set()
        self._english_prefixes: set[str] = set()
        self._sounds: set[tuple[str, ...]] = set()
        self._lengths: set[int] = set()
        self._limit = 0
        for term in self.terms:
            key = re.sub(r"[ \t-]", "", term.casefold())
            if not key or "".join(_UNIT.findall(key)) != key:
                continue
            self._limit = max(self._limit, len(key) + 1)
            _unique(self._exact, key, term)
            self._prefixes.update(key[:i] for i in range(1, len(key)))
            if _HAN.fullmatch(key) and len(key) >= 2:
                sounds = tuple(map(_syllable, key))
                _unique(self._chinese, sounds, term)
                self._sounds.update(sounds[:i] for i in range(1, len(key) + 1))
                self._lengths.add(len(key))
            elif key.isascii() and key.isalpha() and len(key) >= 6:
                _unique(self._english, _phonetic(key), term)
                self._english_prefixes.update(_phonetic(key[:i]) for i in range(1, len(key)))

    def _match(self, key: str, before: str, after: str, chinese: bool,
               seconds: float | None) -> str:
        if key in self._exact:
            return self._exact[key]
        if key.isascii() and key.isalpha() and len(key) >= 5:
            term = self._english.get(_phonetic(key), "")
            canonical = term.replace(" ", "").replace("-", "").casefold()
            return term if term and _one_edit(key, canonical) else ""
        if not chinese or len(key) not in self._lengths or not _HAN.fullmatch(key):
            return ""
        term = self._chinese.get(tuple(map(_syllable, key)), "")
        if not term:
            return ""
        name = re.sub(r"[ \t-]", "", term)
        # 短人名同音歧义大，必须有称呼语境，或有用户确认过的独立口述和相符的时长。
        if len(key) == 2:
            span = self.spans.get(name)
            confirmed = (span and seconds is not None and span[0] <= seconds <= span[1]
                         and not any(c.isalnum() for c in before + after))
            if not (confirmed or _NAME_BEFORE.search(before)
                    or (not before.strip() and _NAME_AFTER.match(after))):
                return ""
        # 保留至少一个相同的字，三个字以内仅允许变一个字。
        same = sum(x == y for x, y in zip(name, key, strict=False))
        return term if same >= (len(key) - 1 if len(key) <= 3 else 1) else ""

    def correct(self, text: str, *, chinese: bool = True, seconds: float | None = None) -> str:
        if not self._limit:
            return text
        units = list(_UNIT.finditer(text))
        out: list[str] = []
        cursor = 0
        for i, unit in enumerate(units):
            start = unit.start()
            if start < cursor or (start and text[start - 1] in "@_/."):
                continue
            key, end = "", start
            best = None
            for j in range(i, len(units)):
                part = units[j]
                if not _SEPARATOR.fullmatch(text[end:part.start()]):
                    break
                key += part.group().casefold()
                end = part.end()
                if len(key) > self._limit:
                    break
                if text[end:].startswith(("_", "/", "@")) or re.match(r"\.\w", text[end:]):
                    continue
                term = self._match(key, text[:start], text[end:], chinese, seconds)
                if term:
                    best = (end, term)
            if best:
                out.append(text[cursor:start])
                cursor, replacement = best
                out.append(replacement)
        return "".join(out) + text[cursor:]

    def preview(self, stable: str, tentative: str, *, chinese: bool) -> tuple[str, str]:
        """热词可能跨两次更新。把可能变化的词尾留在字幕的待确认区，不提前粘贴。"""
        if not self._limit:
            return stable, tentative
        shown = self.correct(stable + tentative, chinese=chinese)
        # 单说一个确认过的名字时，需要等到句末才有完整时长，尾部标点也可能已提交。
        match = chinese and self.spans and re.fullmatch(r"\W*([\u3400-\u9fff]{2})\W*", stable)
        if match:
            name = match[1]
            term = self._chinese.get(tuple(map(_syllable, name)))
            if term != name and term in self.spans:
                return "", shown
        stop = end = len(stable)
        key = ""
        for part in reversed(list(_UNIT.finditer(stable))):
            if not _SEPARATOR.fullmatch(stable[part.end():end]):
                break
            key = part.group().casefold() + key
            end = part.start()
            if len(key) > self._limit:
                break
            if (key in self._prefixes
                    or (key.isascii() and key.isalpha()
                        and _phonetic(key) in self._english_prefixes)
                    or (chinese and self._sounds and _HAN.fullmatch(key)
                        and tuple(map(_syllable, key)) in self._sounds)):
                stop = end
        ready = self.correct(stable[:stop], chinese=chinese)
        if not shown.startswith(ready):
            return "", shown
        return ready, shown[len(ready):]
