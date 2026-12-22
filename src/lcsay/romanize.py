"""中文 → 带声调的汉语拼音（本地生成，首次使用才加载词典）。

读音以 pypinyin 为底，补几条口语里常错的语法规则和用户自己的词典；「不」「一」
标变调，第三声连读不标（学习材料一般也这么写）。按词连写靠 `assets/zh_words.txt`
的小词表做最大概率切分。
"""

from __future__ import annotations

import copy
import math
import re
import threading
from collections.abc import Callable

from . import bubble_layout, furigana, ja_dict
from .chunking import Inline, InlinePerLine, PerLine
from .paths import asset_path
from .zhconv import base_lang, has_kana_or_hangul, to_simplified

_HAN_RUN = re.compile(r"[㐀-䶿一-鿿]+")
_PUNCT = str.maketrans({
    "，": ",", "、": ",", "。": ".", "！": "!", "？": "?", "：": ":", "；": ";",
    "（": "(", "）": ")", "“": '"', "”": '"', "‘": "'", "’": "'", "《": '"', "》": '"',
})
_OPENING = "([\"'“‘《（【「"
_TONE4 = "àèìòùǜ"
_NUMERALS = "零一二三四五六七八九十百千万"

#: (正则，组 1 那个字改读成什么)。只收普遍成立的搭配，个例交给用户词典
_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"[我你他她它们咱就还也都可](得)(?![到了出意罪知以])"), "děi"),
    (re.compile(r"(?:([一-鿿])\1)(地)"), "de"),
    (re.compile(r"[跑走说做玩长吃睡看听唱跳笑哭打写学来去过变飞游](得)(?=[很太好真不挺特非越快慢])"),
     "de"),
    (re.compile(r"[很太好真更么变这那](长)(?![高大辈得])"), "cháng"),
    (re.compile(r"(调)(?=[大小高低]|一下)"), "tiáo"),
    (re.compile(r"睡[^，。！？]{0,2}个(觉)"), "jiào"),
    (re.compile(r"(教)(?=[我你他她]|一下)"), "jiāo"),
    (re.compile(r"(还)(?=钱|给|我[吗呢啊吧！？。]?$)"), "huán"),
    (re.compile(r"(弹)(?=吉他|钢琴|琴|了一下|一下)"), "tán"),
    (re.compile(r"(切)(?=开)"), "qiē"),
)

_lock = threading.Lock()
_words: dict[str, float] | None = None
_unknown = 0.0


def _vocabulary() -> dict[str, float]:
    """词 → 对数概率。"""
    global _words, _unknown
    with _lock:
        if _words is None:
            counts: dict[str, int] = {}
            for line in asset_path("zh_words.txt").read_text("utf-8").splitlines():
                word, _, freq = line.partition(" ")
                counts[word] = int(freq)
            total = math.log(sum(counts.values()) or 1)
            _unknown = -total
            _words = {w: math.log(n) - total for w, n in counts.items()}
        return _words


def segment(run: str) -> list[str]:
    """一串汉字切成词：取整串概率最大的切法。"""
    words = _vocabulary()
    best: list[tuple[float, int]] = [(0.0, 0)] * (len(run) + 1)
    for start in range(len(run) - 1, -1, -1):
        options = []
        for end in range(start + 1, min(start + 4, len(run)) + 1):
            score = words.get(run[start:end])
            if score is None:
                if end - start > 1:
                    continue
                score = _unknown
            options.append((score + best[end][0], end))
        best[start] = max(options)
    out, at = [], 0
    while at < len(run):
        out.append(run[at:best[at][1]])
        at = best[at][1]
    return out


def readings(text: str) -> list[str]:
    """逐字读音（本调，不含「不」「一」变调）；非汉字原样返回，长度与输入一致。"""
    from pypinyin import Style, pinyin

    out = list(text)
    for match in _HAN_RUN.finditer(text):
        syllables = pinyin(match.group(0), style=Style.TONE)
        for offset, syllable in enumerate(syllables):
            out[match.start() + offset] = syllable[0]
    for rule, reading in _RULES:
        for found in rule.finditer(text):
            out[found.start(found.lastindex or 1)] = reading
    for index, char in enumerate(text):
        if char == "一":
            out[index] = "yī"
        elif char == "不":
            out[index] = "bù"
    return out


def _apply_sandhi(text: str, syllables: list[str], word_ends: set[int]) -> None:
    for index, char in enumerate(text[:-1]):
        following = text[index + 1]
        if not _HAN_RUN.match(following):
            continue
        fourth = any(c in _TONE4 for c in syllables[index + 1]) or following == "个"
        if char == "不" and fourth:
            syllables[index] = "bú"
        elif char == "一":
            ordinal = index > 0 and (text[index - 1] in _NUMERALS or text[index - 1] == "第")
            # 「统一」「唯一」这类词尾的一，和日期、读数里的一，保持本调
            tail = index in word_ends and index > 0 and index - 1 not in word_ends
            if not (ordinal or tail or following in _NUMERALS or following in "月号"):
                syllables[index] = "yí" if fourth else "yì"


def parse_overrides(raw: str | None) -> dict[str, list[str]]:
    """用户词典，一行一条：`重庆=chóng qìng`（也认 `chong2 qing4`）。

    只收「汉字=同样个数的音节」，写错的行忽略。
    """
    from pypinyin.contrib.tone_convert import to_tone

    result: dict[str, list[str]] = {}
    for line in (raw or "").replace("＝", "=").splitlines():
        word, sep, spelled = line.partition("=")
        word = to_simplified(word.strip())
        syllables = spelled.split()
        if sep and _HAN_RUN.fullmatch(word) and len(syllables) == len(word):
            result[word] = [to_tone(s) if s[-1].isdigit() else s for s in syllables]
    return result


def _join(syllables: list[str]) -> str:
    joined = syllables[0]
    for syllable in syllables[1:]:
        if syllable[:1] in "aāáǎàoōóǒòeēéěè":
            joined += "'"
        joined += syllable
    return joined


def to_pinyin(text: str, overrides: str = "") -> str:
    """整句拼音；不是中文（没有汉字，或带假名、谚文）返回空串。"""
    text = (text or "").strip()
    if not _HAN_RUN.search(text) or has_kana_or_hangul(text):
        return ""
    text = to_simplified(text)
    syllables = readings(text)
    custom = parse_overrides(overrides) if overrides else {}

    spans: list[tuple[int, int]] = []                # 每个词在原文里的范围
    for match in _HAN_RUN.finditer(text):
        at = match.start()
        for word in segment(match.group(0)):
            spans.append((at, at + len(word)))
            at += len(word)
    _apply_sandhi(text, syllables, {end - 1 for _start, end in spans})

    for word in sorted(custom, key=len, reverse=True):
        for found in re.finditer(re.escape(word), text):
            start, end = found.span()
            syllables[start:end] = custom[word]
            # 用户词条自成一个词：盖掉与它重叠的切分
            cut: list[tuple[int, int]] = []
            for a, b in spans:
                if b <= start or a >= end:
                    cut.append((a, b))
                    continue
                if a < start:
                    cut.append((a, start))
                if b > end:
                    cut.append((end, b))
            spans = sorted([*cut, (start, end)])

    pieces: list[str] = []
    glue = True                                      # 下一段是否直接贴在前面
    at = 0

    def other(chunk: str) -> None:
        nonlocal glue
        for token in re.findall(r"\s+|[A-Za-z0-9]+(?:[.'\-_][A-Za-z0-9]+)*|.",
                                chunk.translate(_PUNCT)):
            if token.isspace():
                glue = False
            elif token.isalnum() or token[0].isalnum():
                pieces.append(token if glue and not pieces else " " + token)
                glue = False
            elif token in _OPENING and not glue:
                pieces.append(" " + token)
                glue = True
            else:
                pieces.append(token)
                glue = token in _OPENING

    for start, end in spans:
        if start > at:
            other(text[at:start])
        word = _join(syllables[start:end])
        pieces.append(word if glue else " " + word)
        glue = False
        at = end
    if at < len(text):
        other(text[at:])
    return "".join(pieces).strip()


#: (通道, 输出语言) → 开关。每一处单独开，默认都关
_SWITCHES = {("mic", "zh"): "pinyin_enabled", ("mic", "ja"): "ja_bubble_enabled",
             ("speaker", "zh"): "speaker_pinyin_enabled", ("speaker", "ja"): "ja_speaker_enabled"}


def _layout(cfg: object, annotate: Callable[[str], str]) -> Callable[[str], str]:
    if not getattr(cfg, "annotate_inline", False):
        return annotate
    return lambda text: Inline(annotate(text))


def for_channel(cfg: object, channel: str) -> Callable[[str], str] | None:
    """这一路要不要带注音：输出是中文（拼音）或日语（读音）且对应开关打开。屏幕文字不带。

    麦克风这路看气泡模板：里面写了哪些读音变量，就备哪些。
    """
    if channel == "mic":
        return _for_bubble(cfg)
    target = {"mic": "target_lang", "speaker": "speaker_target_lang"}.get(channel)
    if target is None:
        return None
    lang = base_lang(str(getattr(cfg, target, "") or ""))
    switch = _SWITCHES.get((channel, lang))
    if switch is None or not getattr(cfg, switch, False):
        return None
    if lang == "ja":
        japanese = _japanese(cfg)
        return _layout(cfg, japanese) if japanese else None
    overrides = str(getattr(cfg, "pinyin_overrides", "") or "")
    return _layout(cfg, lambda text: to_pinyin(text, overrides))


def _wanted(cfg: object, prefix: str) -> list[str]:
    template = bubble_layout.effective(cfg)
    return [name for name in bubble_layout.READINGS if "{" + prefix + name + "}" in template]


def _read(cfg: object, name: str, text: str) -> str:
    """这段字的某一种读音；语言对不上、没有词典时是空串。"""
    if name == "pinyin_reading":
        return to_pinyin(text, str(getattr(cfg, "pinyin_overrides", "") or ""))
    if not ja_dict.installed():
        return ""
    style = "kana" if name == "hiragana_reading" else "romaji"
    return furigana.annotate(text, style, str(getattr(cfg, "ja_overrides", "") or ""))


def _usable(name: str, lang: str) -> bool:
    if name == "pinyin_reading":
        return lang == "zh"
    return lang == "ja" and ja_dict.installed()


def _bundle(cfg: object, lines: list[str], named: dict[str, list[str]]) -> str:
    if not any(named.values()):
        return ""
    kind = InlinePerLine if getattr(cfg, "annotate_inline", False) else PerLine
    return kind(lines, {name: " ".join(found) for name, found in named.items()})


def _for_bubble(cfg: object) -> Callable[[str], str] | None:
    """气泡里译文的读音。两种译文时各按自己的语言。"""
    if not getattr(cfg, "translate_enabled", True):
        return None                             # 不翻译时发的是原话，不按目标语言注音
    langs = [base_lang(code) for code in bubble_layout.languages(cfg)]
    names = [n for n in _wanted(cfg, "") if any(_usable(n, lang) for lang in langs)]
    if not names:
        return None

    def annotate(text: str) -> str:
        parts = text.split("\n", 1) if len(langs) > 1 else [text]
        lines: list[str] = []
        named: dict[str, list[str]] = {name: [] for name in names}
        for part, lang in zip(parts, langs, strict=False):
            mine = ""
            for name in names:
                value = _read(cfg, name, part) if _usable(name, lang) else ""
                if value:
                    named[name].append(value)
                    mine = mine or value
            lines.append(mine)
        return _bundle(cfg, lines, named)

    return annotate


def _japanese(cfg: object) -> Callable[[str], str] | None:
    if not ja_dict.installed():
        return None
    style = str(getattr(cfg, "ja_reading", "romaji") or "romaji")
    overrides = str(getattr(cfg, "ja_overrides", "") or "")
    return lambda text: furigana.annotate(text, style, overrides)


#: (通道, 原话语言) → 开关
_SPOKEN_SWITCHES = {("mic", "zh"): "pinyin_source_enabled",
                    ("mic", "ja"): "ja_bubble_source_enabled",
                    ("speaker", "zh"): "speaker_pinyin_source_enabled",
                    ("speaker", "ja"): "ja_source_enabled"}


def for_source(cfg: object, channel: str, text: str) -> str:
    """给**原话**注音（中文拼音、日语读音）；开关没开、不是这两种语言时返回空串。"""
    spoken = base_lang(str(getattr(cfg, "speaker_source_lang" if channel == "speaker"
                                   else "source_lang", "") or ""))
    if spoken in ("zh", "ja"):
        lang = spoken                     # 选定了语言：只按这种语言注
    elif spoken in ("auto", ""):          # 自动：有假名算日语，否则当中文（没汉字就注不出）
        lang = "ja" if furigana.is_japanese(text) else "zh"
    else:
        return ""
    switch = _SPOKEN_SWITCHES.get((channel, lang))
    if switch is None or not getattr(cfg, switch, False):
        return ""
    if channel == "speaker" and base_lang(
            str(getattr(cfg, "speaker_target_lang", "") or "")) == lang:
        return ""                       # 译文就是这种语言，注译文那一行就够了
    if lang == "ja":
        annotate = _japanese(cfg)
        return annotate(text) if annotate else ""
    return to_pinyin(text, str(getattr(cfg, "pinyin_overrides", "") or ""))


def for_window_mine(cfg: object, src: str, dst: str) -> tuple[str, str, bool]:
    """扬声器窗口里「我」那一行的注音：(原话的, 译文的, 是否同行)。

    按扬声器窗口自己的开关来（和对方那几行一样），语言换成我说的和我翻成的。
    """
    view = copy.copy(cfg)
    view.speaker_source_lang = getattr(cfg, "source_lang", "")          # type: ignore[attr-defined]
    view.speaker_target_lang = (getattr(cfg, "target_lang", "")        # type: ignore[attr-defined]
                                if getattr(cfg, "translate_enabled", True) else "")
    annotate = None
    if src != dst and not getattr(cfg, "second_target", ""):
        annotate = for_channel(view, "speaker")
    spoken = for_source(view, "speaker", src) if src else ""
    translated = annotate(dst) if annotate and dst else ""
    return spoken, str(translated), bool(getattr(cfg, "annotate_inline", False))


def for_spoken(cfg: object) -> Callable[[str], str] | None:
    """气泡里我的原话的读音：模板里写了哪种就备哪种。"""
    names = _wanted(cfg, bubble_layout.ORIGINAL)
    if not names:
        return None

    def annotate(text: str) -> str:
        spoken = base_lang(str(getattr(cfg, "source_lang", "") or ""))
        if spoken in ("", "auto"):                # 有假名算日语，否则当中文
            spoken = "ja" if furigana.is_japanese(text) else "zh"
        named: dict[str, list[str]] = {}
        for name in names:
            value = _read(cfg, name, text) if _usable(name, spoken) else ""
            if value:
                named[bubble_layout.ORIGINAL + name] = [value]
        first = next(iter(named.values()), [""])[0]
        return _bundle(cfg, [first], named)

    return annotate
