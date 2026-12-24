"""有人叫我：在对方说的话里找我的名字（或别的想留意的词），找到了就提醒一声。

语音识别听名字常听错字：中文按读音比（小李 / 小丽算同一个），英文名差一个字母也算。
只在本机比对，不联网。
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Callable
from functools import lru_cache
from typing import Any

import numpy as np

from .chime import RATE, Chime
from .soundpad import SYSTEM_DEFAULT

#: 英文名至少这么长，才允许听错一个字母（短的差一个字母就是别的词了）
LOOSE_LEN = 5
#: 连着被叫时，两次提示音至少隔这么久
RING_GAP_S = 4.0
_SPLIT = re.compile(r"[,，、;；\n]+")
_WORD = re.compile(r"[^\W_]+")
_POSSESSIVE = re.compile(r"['’]s\b")
_HAN = re.compile(r"[㐀-䶿一-鿿]+")
_CJK = re.compile(r"[\u3040-\u30ff㐀-䶿一-鿿\uac00-\ud7a3]")


def words_of(raw: str) -> tuple[str, ...]:
    """设置里那一行 → 词表。"""
    return tuple(dict.fromkeys(w.strip() for w in _SPLIT.split(raw or "") if w.strip()))


def _plain(text: str) -> str:
    """统一全半角、大小写、片假名；只留文字和数字。"""
    folded = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c
                   for c in folded if c.isalnum() or c == "ー")


@lru_cache(maxsize=64)
def _sounds(han: str) -> tuple[str, ...]:
    from pypinyin import lazy_pinyin

    return tuple(lazy_pinyin(han))


def _same_sound(text: str, name: str) -> bool:
    want = _sounds(name)
    for run in _HAN.findall(text):
        if len(run) < len(name):
            continue
        have = _sounds(run)
        if any(have[i:i + len(want)] == want for i in range(len(have) - len(want) + 1)):
            return True
    return False


def _close(word: str, name: str) -> bool:
    """差不超过一个字母（换、多、少各算一处），开头的字母要一样。"""
    if word == name:
        return True
    if len(name) < LOOSE_LEN or word[:1] != name[:1] or abs(len(word) - len(name)) > 1:
        return False
    i = 0
    while i < min(len(word), len(name)) and word[i] == name[i]:
        i += 1
    return word[i + 1:] == name[i + 1:] or word[i:] == name[i + 1:] or word[i + 1:] == name[i:]


def _spelled(tokens: list[str], name: str) -> bool:
    """英文之类按词比；名字常被听成分开的两个词，相邻的词拼起来也试。"""
    for start in range(len(tokens)):
        joined = ""
        for token in tokens[start:]:
            joined += token
            if _close(joined, name):
                return True
            if len(joined) > len(name):
                break
    return False


def find(text: str, words: tuple[str, ...]) -> str:
    """`text` 里提到了 `words` 里的哪一个；没有返回空串。"""
    if not text or not words:
        return ""
    plain = _plain(text)
    tokens: list[str] | None = None
    for word in words:
        name = _plain(word)
        if not name:
            continue
        if _CJK.search(name):
            if name in plain or (len(name) >= 2 and _HAN.fullmatch(name)
                                 and _same_sound(plain, name)):
                return word
            continue
        if tokens is None:
            folded = unicodedata.normalize("NFKC", _CJK.sub(" ", text)).casefold()
            tokens = _WORD.findall(_POSSESSIVE.sub("", folded).replace("'", ""))
        if _spelled(tokens, name):
            return word
    return ""


def synth_bell() -> np.ndarray:
    """「叮咚」两声，音量柔和。(n, 2) float32。"""
    note = 0.34
    out = np.zeros(int(RATE * (0.13 + note)))
    for start, pitch in ((0.0, 1046.5), (0.13, 784.0)):
        t = np.arange(int(RATE * note)) / RATE
        tone = np.sin(2 * np.pi * pitch * t) + 0.25 * np.sin(4 * np.pi * pitch * t)
        at = int(RATE * start)
        out[at:at + len(t)] += tone * np.exp(-t * 11.0) * np.minimum(1.0, t / 0.004)
    out *= np.minimum(1.0, np.arange(len(out), 0, -1) / (RATE * 0.02))    # 收尾别咔一声
    out *= 0.7 / max(1e-6, float(np.abs(out).max()))
    return np.repeat(out.astype(np.float32)[:, None], 2, axis=1)


class Bell(Chime):
    """叫到我时响一声：只放给自己听，不送进虚拟声卡。"""

    def sound(self) -> tuple[str, float]:
        return "", float(getattr(self._settings(), "mention_volume", 0.5))

    def builtin(self) -> np.ndarray:
        return synth_bell()

    def targets(self) -> list[str]:
        return [str(getattr(self._settings(), "playback_device", "") or "") or SYSTEM_DEFAULT]


class Mention:
    """盯着扬声器通道：一句话里叫到我就提醒一次。

    说到一半就提醒，不等整句说完；同一句只算一次。`found(词, 原文, 句号, 是否已说完)`。
    """

    def __init__(self, settings: Callable[[], Any],
                 found: Callable[[str, str, int, bool], None],
                 ring: Callable[[], None], clock: Callable[[], float] = time.monotonic) -> None:
        self._settings = settings
        self._found = found
        self._ring = ring
        self._clock = clock
        self._told = ""                     # 正在说的这一句已经提醒过的词
        self._rang = -1e9

    def _words(self) -> tuple[str, ...]:
        return words_of(str(getattr(self._settings(), "mention_words", "") or ""))

    def hear(self, text: str) -> None:
        """还没说完：只给已经确定的字，猜的不算。"""
        if self._told or not text:
            return
        word = find(text, self._words())
        if word:
            self._told = word
            self._tell(word, text, 0, False)

    def finish(self, text: str, line: int = 0) -> None:
        """这一句说完了。说到一半时提醒过的，标记已经在那一行上。"""
        told, self._told = self._told, ""
        word = find(text, self._words()) if text and not told else ""
        if word:
            self._tell(word, text, line, True)

    def _tell(self, word: str, text: str, line: int, final: bool) -> None:
        self._found(word, text, line, final)
        now = self._clock()
        if getattr(self._settings(), "mention_sound", True) and now - self._rang >= RING_GAP_S:
            self._rang = now
            self._ring()
