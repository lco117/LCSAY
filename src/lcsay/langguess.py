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


# ---------------------------------------------------------------------------
# 「这句话确实就是我的语言，不用翻译」：宁可多翻一次，也不能把外语当成自己的话放过去
# ---------------------------------------------------------------------------
#: 只有粤语口语才这么写；普通话听众看不懂，仍然要翻
_CANTONESE = ("嘅", "咗", "唔", "冇", "哋", "啲", "嗰", "喺", "嚟", "佢", "咁", "嘢",
              "點解", "点解", "係咪", "乜嘢", "邊度", "边度")
#: 日语汉字里中文不用的字形：整句没有假名时靠它们认出来
_JAPANESE_ONLY = frozenset(
    "気円図対応沢渋駅楽歳総観検験変続読売写実発転帰団戦拠歩毎黒竜桜匂込働峠辻畑")
#: 中文里到处都是、日语汉字词里几乎没有的字。没有语言标记时要见到它们才敢说是中文：
#: 「設定」「開始」这种纯汉字的日文菜单，光看字形和中文分不开
_CHINESE_MARKS = frozenset("我你您这這那吗嗎呢们們吧啊呀很说說没沒让讓给給还還嘛哪谁誰她它")
#: 英语里最常见的虚词。拉丁字母的语言靠字形分不开，只能看词
_ENGLISH = (
    "the a an and or but if so to of in on at for with from is are was were am be been it its "
    "it's i i'm you your you're he she we they them his her my me our this that that's these "
    "there here what who where when why how do does did don't can can't will would could should "
    "have has had not no yes yeah ok okay just like know think get got go going want about all "
    "out up")
_ENGLISH_WORDS = frozenset(_ENGLISH.split())
#: 几个汉字顶一个外文单词的分量：中文里夹着的 GitHub、issue 按词算，不按字母算
_HAN_PER_WORD = 1.5


def _words(text: str) -> list[str]:
    """文字里的拉丁字母单词（小写，撇号算在词里）。"""
    out: list[str] = []
    word = ""
    for ch in (text or "").lower().replace("’", "'"):
        if (ch.isalpha() and _script(ch) == "latin") or (ch == "'" and word):
            word += ch
        elif word:
            out.append(word.strip("'"))
            word = ""
    if word:
        out.append(word.strip("'"))
    return [w for w in out if w]


def already(text: str, lang: str, heard: str = "") -> bool:
    """`text` 是不是已经是 `lang`，可以原样给人看、不用翻译。

    `heard`：识别模型说这句是什么语言（zh / yue / ja / en …），没有就是空串。它和字形
    两边都对得上才算；没有它时，中日韩看字形，英语看虚词，其它拿不准的一律当「要翻」。
    """
    base = (lang or "").split("-")[0].lower()
    tag = (heard or "").split("-")[0].lower()
    if tag and tag != base:
        return False
    counts = script_counts(text)
    if not counts:
        return False
    foreign = len(_words(text))
    kana, han, hangul = counts.get("kana", 0), counts.get("han", 0), counts.get("hangul", 0)
    if base == "zh":
        if kana or hangul or counts.get("cyrillic") or not han:
            return False
        if any(mark in text for mark in _CANTONESE):
            return False
        if not tag and (any(ch in _JAPANESE_ONLY for ch in text)
                        or not any(ch in _CHINESE_MARKS for ch in text)):
            return False
        own = han / _HAN_PER_WORD
    elif base == "ja":
        if hangul or counts.get("cyrillic") or not (kana or (tag and han)):
            return False
        own = (kana + han) / _HAN_PER_WORD
    elif base == "ko":
        if kana or counts.get("cyrillic") or not hangul:
            return False
        own = (hangul + han) / _HAN_PER_WORD
    elif base in _LATIN_FAMILY:
        if not matches(text, lang):
            return False
        if tag:
            return True
        words = _words(text)
        known = sum(1 for word in words if word in _ENGLISH_WORDS)
        return base == "en" and len(words) >= 3 and known / len(words) >= 0.4
    elif base in _CYRILLIC_FAMILY:
        return bool(tag) and matches(text, lang)
    else:
        return False
    return own / (own + foreign) >= DOMINANT
