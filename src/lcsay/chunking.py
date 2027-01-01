"""把「原文 + 译文」切成符合 chatbox 长度限制的消息。

规则（按顺序执行）：
1. 先把段落按标点切成小句，逐句翻译，保证每条消息里译文和原文一一对应。
2. 再贪心地把相邻小句装进同一条消息，直到加下一句会超过 limit。
3. 若单条小句本身就超长，分成几页：断在句末、逗号、空格这些地方（见 paging.py），
   每页放同一段话的译文和原文；两种译文时每页两种都有，这时不带原文。

VRChat chatbox 单条消息上限 144 字符（按 Unicode 码点计），默认 limit=140，
留出 4 个字符余量。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache, partial

from . import paging
from .bubble_layout import ORIGINAL, READINGS

Romanize = Callable[[str], str]
#: chatbox 最多 9 行。一行能放多宽（半角单位，汉字算 2）是估计值
MAX_LINES = 9
LINE_UNITS = 46
#: 上一页剩的地方少于这么多字，就不把长句的开头塞进去了
MIN_FILL = 40

# 中文与西文句末/句中标点，按「先切强停顿、再切弱停顿」的顺序使用
STRONG_BREAKS = "。！？!?；;…\n"
WEAK_BREAKS = "，,、：:"
QUOTES = "「」『』“”\"'`（）()【】[]"
NL = chr(10)

_BREAK_CLASS = re.escape(STRONG_BREAKS)
_SENTENCE_RE = re.compile(rf"[^{_BREAK_CLASS}]*[{_BREAK_CLASS}]+|[^{_BREAK_CLASS}]+$")
# 句尾只抹句号，不动 ！？… 这些语气标点；中间的标点一律保留
_TAIL_PERIODS = "。．."


def resolve_separator(value, default: str = NL) -> str:
    """把「句间分隔」配置归一化成真正的分隔符。

    - `nl`/`newline`/`lf`（以及字面的反斜杠 n）→ 换行（一句一行，默认）
    - `space` → 一个空格
    - `none`/`off`/`no`/`concat`/`direct` → 空串，直接接在后面，
      既不分行也不空格
    - 其它非空字符串原样当分隔符
    - None / 非字符串 → 默认（换行）；字面空串也按「无分隔」处理

    VRChat 的 chatbox 会按换行渲染成多行，一句一行比空格隔开清楚得多。
    """
    if not isinstance(value, str):
        return default
    if value == "":
        return ""
    if value == " ":
        return " "
    key = value.strip().lower()
    if key in ("nl", "newline", "line", "lf", chr(92) + "n"):
        return NL
    if key in ("space", "blank", "sameline"):
        return " "
    if key in ("none", "off", "no", "concat", "direct", "join", "无", "不分行", "直接"):
        return ""
    if key in ("default", "auto"):
        return default
    return value


@dataclass
class Message:
    """一条待发送的 chatbox 消息。"""

    text: str
    pairs: list[tuple[str, str]] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.text)


def split_sentences(text: str) -> list[str]:
    """按强停顿标点切句，标点保留在前一句末尾。"""
    text = (text or "").strip()
    if not text:
        return []
    parts = [m.group(0).strip() for m in _SENTENCE_RE.finditer(text)]
    return [p for p in parts if p]


def strip_tail_period(text: str) -> str:
    """去掉结尾的句号（中英文都算），中间的标点不动。

    一句话说完的那个「。」在气泡里很碍眼，而「！」「？」「…」有语气信息，不能动。
    """
    out = (text or "").rstrip()
    while out and out[-1] in _TAIL_PERIODS:
        out = out[:-1].rstrip()
    return out


def line_count(text: str) -> int:
    """估算上屏后的行数：显式换行 + 过长行的自动折行。"""
    total = 0
    for line in text.split(NL):
        units = sum(2 if ord(c) >= 0x2E80 else 1 for c in line)
        total += max(1, -(-units // LINE_UNITS))
    return total


class Inline(str):
    """注音要和正文排在同一行时，用它包住注音串。"""


class PerLine(str):
    """两种译文的注音：`lines` 按译文的行对应（某种语言注不了就是空串）；
    整个当字符串用时是非空的那几行。"""

    lines: tuple[str, ...]

    #: 按种类分的读音（模板变量名 → 读音）
    named: dict[str, str]

    def __new__(cls, readings, named: dict[str, str] | None = None) -> PerLine:
        self = str.__new__(cls, NL.join(r for r in readings if r))
        self.lines = tuple(readings)
        self.named = dict(named or {})
        return self


class InlinePerLine(PerLine, Inline):
    """同上，但要排在各自那行译文后面。"""


def _interleave(translated: str, roman: PerLine) -> str:
    """每行译文后面跟它自己的读音。"""
    out: list[str] = []
    for index, line in enumerate(translated.split(NL)):
        reading = strip_tail_period(roman.lines[index]) if index < len(roman.lines) else ""
        if reading and isinstance(roman, Inline):
            out.append(f"{line} [{reading}]")
        else:
            out.extend(part for part in (line, reading) if part)
    return NL.join(out)


# ---------- 气泡模板 ----------
# 一条气泡长什么样由模板定：{translation} {original} 摆在哪、前后加什么符号、哪里换行（写 \n）。
# 用户没写过自己的，就是上面那组按钮对应的预设；预设走原来的排版逻辑，一个字都不变。
TEMPLATE_MAX = 300
#: {translation1} {translation2} 是两种译文；读音按种类分，原话的读音加 original_ 前缀
TRANSLATED = ("translation1", "translation2")
_READING_HOLES = (*READINGS, *(ORIGINAL + name for name in READINGS))
HOLES = (*TRANSLATED, "original", *_READING_HOLES)
#: 早期写法读进来时换成现在的
_ALL_TRANSLATED = "{translation1} {translation2}"
_ANY_READING = "".join("{%s}" % name for name in READINGS)                   # noqa: UP031
_ANY_ORIGINAL = "".join("{original_%s}" % name for name in READINGS)         # noqa: UP031
_OLD_HOLES = {"译文": _ALL_TRANSLATED, "translation": _ALL_TRANSLATED,
              "译文1": "{translation1}", "译文2": "{translation2}", "原文": "{original}",
              "注音": _ANY_READING, "原文注音": _ANY_ORIGINAL}
_TOKEN = re.compile(r"\{[a-z_0-9]+(?::[^{}]*)?\}")
#: 模板里的看板变量（{time} {song} …）现在的值，界面定时喂进来
_extras: dict[str, str] = {}
#: 原文在前、译文放在括号里的排法
_BRACKETED = re.compile(r"\{original\}.*[(（]\{translation1\}")
_OPENERS = "(（[【「『<《"
_CLOSERS = ")）]】」』>》"
_LOOSE = " \t-–—|/·→:：,，、"           # 某一块是空的时，它旁边悬着的连接符号一起去掉
_template = ""
#: 开着翻译时，译文和原文一样（中译中）也两份都排出来；只发原文时只排一份
_keep_same = False


def set_keep_same(on: object) -> None:
    global _keep_same
    _keep_same = bool(on)


def has_translation(template: str) -> bool:
    """模板里有没有放译文的位置。"""
    return any("{" + name + "}" in template for name in TRANSLATED)


def clean_template(text: object) -> str:
    """整理用户写的模板；译文和原文一个位置都没有的不算数（返回空）。"""
    body = str(text or "").replace("\r", "").replace(NL, "\\n").strip()
    for before, after in _OLD_HOLES.items():
        body = body.replace("{" + before + "}", after)
    body = body[:TEMPLATE_MAX]
    return body if has_translation(body) or "{original}" in body else ""


def extra_tokens(template: str) -> list[str]:
    """模板里不是这句话本身的占位符（看板变量）。"""
    return [t for t in _TOKEN.findall(template) if t[1:-1] not in HOLES]


def set_extras(values: dict[str, str]) -> None:
    global _extras
    _extras = dict(values)


def set_template(text: object) -> None:
    global _template
    _template = clean_template(text)


def fill_template(template: str, values: dict[str, str],
                  extras: dict[str, str] | None = None) -> str:
    """把值填进模板。某一块是空的，连它外面的括号和旁边的连接符号一起去掉。"""
    out = template.replace("\\n", NL)
    dropped = False
    extras = _extras if extras is None else extras
    values = {**extras, **values}
    filled: dict[str, str] = {}                  # 占位字符 -> 值，清理完模板再填进去
    for index, name in enumerate((*HOLES, *extras)):
        key = "{" + name + "}"
        if key not in out:
            continue
        value = values.get(name, "")
        if value:
            # 下面要削掉悬空的连接符号：正文不能先放进去，否则译文开头结尾的 - / : 也被削掉
            mark = chr(0xE000 + index)
            out = out.replace(key, mark)
            filled[mark] = value
            continue
        dropped = True
        wrapped = (rf"[ \t]*[{re.escape(_OPENERS)}][ \t]*{re.escape(key)}"
                   rf"[ \t]*[{re.escape(_CLOSERS)}]")
        loose = f"[ \\t{re.escape(_LOOSE.replace(' ', '').replace(chr(9), ''))}]+"
        out = re.sub(wrapped, "", out)
        for pattern in (re.escape(key) + loose, loose + re.escape(key), re.escape(key)):
            if re.search(pattern, out):
                out = re.sub(pattern, "", out, count=1)
                break
    if dropped:
        out = NL.join(line.strip(_LOOSE) for line in out.split(NL))
    for mark, value in filled.items():
        out = out.replace(mark, value)
    return NL.join(line for line in out.split(NL) if line.strip()).strip()


def format_pending(source: str, show_source: bool = True, source_first: bool = False) -> str:
    """译文还没出来时的原文：照成句气泡的排法摆好，译文的位置先空着。

    默认排法是「(原文)」，译文到了变成「译文 (原文)」；自定义模板里写的字和符号照样显示，
    只有因为译文没到而空着的括号去掉。气泡里本来就不放原文时（「只发译文」、模板里没写
    `{original}`）返回空：原话没有位置可放，气泡等译文出来再换。
    """
    source = strip_tail_period((source or "").strip())
    if not source or not show_source or (_template and "{original}" not in _template):
        return ""
    if not _template:
        return source if source_first else f"({source})"
    out = _template.replace("\\n", NL)
    for name in (*TRANSLATED, *_READING_HOLES):
        out = out.replace("{" + name + "}", "")
    out = re.sub(rf"[ \t]*[{re.escape(_OPENERS)}][ \t]*[{re.escape(_CLOSERS)}]", "", out)
    out = out.replace("{original}", source)
    for name, value in _extras.items():
        out = out.replace("{" + name + "}", value)
    return NL.join(" ".join(line.split()) for line in out.split(NL) if line.strip())


def _from_template(translated: str, source: str, roman: str, source_roman: str,
                   template: str, extras: dict[str, str] | None) -> str:
    """按模板排：写了什么放什么，软件不另外加行、加读音。"""
    if not has_translation(template):           # 只发原文：上游可能已经把重复的那份去掉了
        translated, source = "", source or translated
    first, _, second = translated.partition(NL)
    values = {"translation1": first, "translation2": second, "original": source}
    values.update(dict.fromkeys(_READING_HOLES, ""))
    for reading in (roman, source_roman):
        for name, text in getattr(reading, "named", {}).items():
            values[name] = strip_tail_period(text) if text else ""
    out = fill_template(template, values, extras)
    if first and not source and _BRACKETED.search(template) and out[:1] in "(（" and (
            out[-1:] in ")）"):
        out = out[1:-1].strip()                 # 括号是用来和原文隔开的：没有原文就不要了
    return out


def format_pair(translated: str, source: str, show_source: bool = True,
                roman: str = "", source_first: bool = False, source_roman: str = "",
                bare: bool = False, template: str | None = None,
                extras: dict[str, str] | None = None) -> str:
    """格式化成 "Hola (你好)"；两侧的句尾句号都抹掉。

    `source_first`：反过来，原文在前、译文放进括号："你好 (Hola)"。

    带注音时默认分三行：译文 / 注音 / (原文)；注音是 `Inline` 时排成一行：译文 [注音] (原文)。
    译文本身是两行（气泡双语）时原文另起第三行，不加括号。
    `source_roman` 是原文的注音：跟在原文后面（同一行时放进方括号）。
    """
    translated = strip_tail_period((translated or "").strip())
    source = strip_tail_period((source or "").strip().strip(QUOTES).strip())
    dedup = source == translated and not _keep_same
    if dedup:                                   # 不翻译：别排成「A (A)」
        source = ""
    if not show_source or not source:
        source = source_roman = ""
    template = _template if template is None else template
    if template and not bare:
        return _from_template(translated, source, roman, source_roman, template, extras)
    below = ""                                  # 原文注音另起一行时放这
    if source_roman and isinstance(source_roman, Inline):
        source = f"{source} [{strip_tail_period(source_roman)}]"
    elif source_roman:
        below = strip_tail_period(source_roman)
    if source_first and source and translated:
        return _source_first(translated, source, roman, below)
    if isinstance(roman, PerLine) and roman and NL in translated:
        body = _interleave(translated, roman)
        out = f"{body}{NL}({source})" if source else body
    elif isinstance(roman, Inline) and roman:
        line = f"{translated} [{strip_tail_period(roman)}]"
        out = f"{line} ({source})" if source else line
    elif roman:
        lines = [translated, strip_tail_period(roman), f"({source})" if source else ""]
        out = NL.join(line for line in lines if line)
    elif not source:
        out = translated
    elif NL in translated:
        out = f"{translated}{NL}({source})"
    else:
        out = f"{translated} ({source})"
    return f"{out}{NL}{below}" if below else out


def _source_first(translated: str, source: str, roman: str, below: str = "") -> str:
    """原句在前，译文（连同它的注音）都放在括号里；双语的两行并成一行。"""
    if isinstance(roman, PerLine) and isinstance(roman, Inline) and roman:
        translated, roman = _interleave(translated, roman), ""
    inner = translated.replace(NL, " / ")
    if isinstance(roman, Inline) and roman:
        inner, roman = f"{inner} [{strip_tail_period(roman)}]", ""
    if roman:
        parts = [source, below, f"({inner})", strip_tail_period(roman)]
    elif below:
        parts = [source, below, f"({inner})"]
    else:
        return f"{source} ({inner})"
    return NL.join(part for part in parts if part)


def split_for_translation(text: str, max_source_chars: int = 48) -> list[str]:
    """把一段 ASR 文本切成适合「逐句独立翻译」的小句。

    这是整套翻译质量的关键：先切原文再翻译，译文和原文才能严格对应；
    反过来先翻译再硬切，译文与原文就错位了。
    """
    out: list[str] = []
    for sentence in split_sentences(text):
        if len(sentence) <= max_source_chars:
            out.append(sentence)
            continue
        buf = ""
        for ch in sentence:
            buf += ch
            if ch in WEAK_BREAKS and len(buf) >= max_source_chars // 2:
                out.append(buf.strip())
                buf = ""
        if buf.strip():
            out.append(buf.strip())
    final: list[str] = []
    for piece in out:
        while len(piece) > max_source_chars:
            final.append(piece[:max_source_chars])
            piece = piece[max_source_chars:]
        if piece:
            final.append(piece)
    return [f for f in final if f]


def split_even(text: str, n: int, limit: int) -> list[str]:
    """把文本尽量均匀地切成 n 段，优先在空格处断开，每段不超过 limit。"""
    text = (text or "").strip()
    if n <= 1 or not text:
        return [text]
    if len(text) <= n:
        return list(text)

    if " " in text:
        tokens, joiner = text.split(), " "
    else:
        tokens, joiner = list(text), ""

    target = max(1, -(-len(text) // n))  # 向上取整
    parts: list[str] = []
    buf = ""
    for tok in tokens:
        candidate = (buf + joiner + tok) if buf else tok
        if len(candidate) > target and buf and len(parts) < n - 1:
            parts.append(buf)
            buf = tok
        else:
            buf = candidate
    if buf:
        parts.append(buf)

    out: list[str] = []
    for piece in parts:
        while len(piece) > limit:
            out.append(piece[:limit])
            piece = piece[limit:]
        if piece:
            out.append(piece)
    return out


def cut_at(text: str, room: int) -> str:
    """从 text 切出不超过 room 的一小段，优先断在标点或空格后面。

    切不动才硬切 —— 但断点只往回找 40 个字符，再远就不值得（那等于把半句
    译文丢掉换一个标点）。西语一个词能到 12 个字符，硬切很容易劈成
    「compasi / ón」，所以空格也算断点。
    """
    if room <= 0 or not text:
        return ""
    if len(text) <= room:
        return text
    head = text[:room]
    floor = max(0, room - 40)
    for i in range(len(head) - 1, floor - 1, -1):
        if head[i] in STRONG_BREAKS or head[i] in WEAK_BREAKS or head[i] == " ":
            return head[:i + 1]
    return head


def _split_pages(translated: str, source: str, limit: int, fmt: Callable[[str, str], str],
                 first: int = 0, lines_max: int = MAX_LINES,
                 ) -> tuple[list[tuple[str, str]], float] | None:
    """把放不进一条气泡的一句分成几页，每页是同一段话的 (译文, 原文)。

    `fmt` 把一页的译文和原文排成气泡里的字；译文有两种时一行一种，每页上两种都有。
    `first`：第一页只能放这么多字（前面已经有上一句剩下的内容），0 = 和别的页一样。
    同时返回断得最别扭的一处有多别扭；怎么分都放不下（模板自己的字就占满了）返回 None。
    """
    if _template and not has_translation(_template):    # 气泡里只有原文：只按它来分
        translated, source = "", source or translated
    lines = [line for line in translated.split(NL) if line.strip()] or [""]

    def join(piece: list[str]) -> str:
        if len(piece) == 1:
            return piece[0]
        return NL.join(strip_tail_period(line.strip()) for line in piece if line.strip())

    found = paging.plan([*lines, source], lambda page: fmt(join(page[:-1]), page[-1]),
                        partial(_fits, lines=lines_max), limit, first)
    if found is None:
        return None
    pages, rough = found
    return [(join(page[:-1]), page[-1]) for page in pages], rough


def align_split(translated: str, source: str, limit: int = 140, show_source: bool = True,
                source_first: bool = False) -> list[tuple[str, str]]:
    """一对 (译文, 原文) 分成几页；放得下就是一页。原文不上屏时整段跟着第一页走。"""
    translated, source = (translated or "").strip(), (source or "").strip()

    def fmt(t: str, s: str) -> str:
        return format_pair(t, s, show_source, source_first=source_first)

    if _fits(fmt(translated, source), limit):
        return [(translated, source)]
    found = _split_pages(translated, source if show_source else "", limit, fmt)
    pages = found[0] if found else _split_lines(fmt(translated, source).split(NL), limit)
    return pages if show_source else [(pages[0][0], source), *pages[1:]]


def _split_lines(lines: list[str], limit: int) -> list[tuple[str, str]]:
    """排好的几行按字数装页：正常的分法都放不下时（模板自己的字太多）才用。"""
    pages: list[str] = []
    buf = ""
    for line in lines:
        left = line.strip()
        while left:
            part = cut_at(left, limit)
            left = left[len(part):].strip()
            joined = f"{buf}{NL}{part.strip()}" if buf else part.strip()
            if len(joined) <= limit:
                buf = joined
            else:
                pages.append(buf)
                buf = part.strip()
    if buf:
        pages.append(buf)
    return [(page, "") for page in pages]


def _fits(block: str, limit: int, lines: int = MAX_LINES) -> bool:
    return len(block) <= limit and line_count(block) <= lines


def cap_pages(messages: list[Message], max_pages: int, limit: int = 140) -> list[Message]:
    """页数上限：一页页翻下去没有头也不行。

    chatbox 只有一条可见，翻页是串行的（A 独占），6 页 × 5 秒 = 30 秒才轮到下一句。
    `page_max` 给这种极端长句兜底：超出的内容并进最后一页，末尾加省略号。
    """
    if max_pages <= 0 or len(messages) <= max_pages:
        return messages
    last = messages[max_pages - 1]
    merged = last.text + " " + " ".join(m.text for m in messages[max_pages:])
    kept = list(messages[: max_pages - 1])
    room = max(0, limit - 1)
    kept.append(Message(text=rest_head(merged, room), pairs=list(last.pairs)))
    return kept


def rest_head(text: str, room: int) -> str:
    """截到 room 以内并加省略号（room 已经给省略号留了一位）。"""
    body = (text or "").strip()
    if len(body) <= room:
        return body
    return body[:room].rstrip() + "…"


def build_messages(pairs, limit: int = 140, show_source: bool = True, separator: str = NL,
                   romanize: Romanize | None = None, source_first: bool = False,
                   source_romanize: Romanize | None = None, lines: int = MAX_LINES):
    """把 (译文, 原文) 序列装箱成若干条消息。

    贪心策略：能合并就合并，合并后超过 limit 就开新消息。译文与原文永不拆散。
    `separator` 是**句与句之间**放什么：默认换行（chatbox 里三句话分三行最清楚）。
    `lines`：最多占几行（上面还要放看板时少于 9 行）。
    """
    separator = resolve_separator(separator)
    messages: list[Message] = []
    current = Message(text="")
    current_pairs: list[tuple[str, str]] = []

    def flush() -> None:
        nonlocal current, current_pairs
        if current.text:
            messages.append(Message(text=strip_tail_period(current.text.strip()),
                                    pairs=current_pairs))
        current = Message(text="")
        current_pairs = []

    def reopen() -> None:
        """长句翻到最后一页还有空：下一句接着往这一页里放，和没翻过页的气泡一样。"""
        nonlocal current, current_pairs
        last = messages.pop()
        current, current_pairs = Message(text=last.text), list(last.pairs)

    # 分页时同一段字要反复试排，读音查一次就够
    romanize = lru_cache(maxsize=None)(romanize) if romanize else None
    source_romanize = lru_cache(maxsize=None)(source_romanize) if source_romanize else None
    for translated, source in pairs:
        translated = (translated or "").strip()
        source = (source or "").strip()
        if not translated and not source:
            continue
        annotate = romanize
        if source == translated and not _keep_same:   # 只有一份内容，分页时别按两份算
            source = ""
            annotate = romanize or source_romanize      # 发的是原话：按原话注音

        def fmt(t: str, s: str, _annotate=annotate) -> str:
            return format_pair(
                t, s, show_source, _annotate(t) if _annotate and t else "", source_first,
                source_romanize(s) if source_romanize and s and show_source else "")

        two = NL in translated and (not _template or "{translation2}" in _template)
        candidate_text = fmt(translated, source)
        if two and source and not _fits(candidate_text, limit, lines):
            # 两种译文加上我的原话一页放不下：原话对方看不懂，不带了
            source = ""
            candidate_text = fmt(translated, source)
        annotated = bool((annotate and translated and annotate(translated))
                         or (source_romanize and source and show_source
                             and source_romanize(source)))
        if not _fits(candidate_text, limit, lines):
            shown = source if show_source else ""
            split = _split_pages(translated, shown, limit, fmt, lines_max=lines)
            if split is None:
                flush()
                for page, _ in _split_lines(candidate_text.split(NL), limit):
                    messages.append(Message(text=strip_tail_period(page), pairs=[(page, "")]))
                reopen()
                continue
            aligned, rough = split
            # 反正要翻页：先把前面那条剩下的地方填满，再接着往后翻（填进去的那一截断得更别扭就算了）
            glue = NL if annotated or NL in current.text else separator
            room = limit - len(current.text) - len(glue)
            if current.text and not two and room >= MIN_FILL:
                filled = _split_pages(translated, shown, limit, fmt, room, lines)
                merged = f"{current.text}{glue}{fmt(*filled[0][0])}" if filled else ""
                if filled and filled[1] <= rough and _fits(merged, limit, lines):
                    current.text = merged
                    current_pairs = [*current_pairs, filled[0][0]]
                    aligned = filled[0][1:]
            flush()
            for t, s in aligned:
                messages.append(Message(text=strip_tail_period(fmt(t, s).strip()),
                                        pairs=[(t, s)]))
            reopen()
            continue

        # 三行块之间只能换行，否则下一句会接在上一句原文的尾巴上
        glue = NL if annotated or NL in candidate_text or NL in current.text else separator
        merged = ((current.text + glue + candidate_text).strip()
                  if current.text else candidate_text)
        if not _fits(merged, limit, lines):
            flush()
            current.text = candidate_text
            current_pairs = [(translated, source)]
        else:
            current.text = merged
            current_pairs = [*current_pairs, (translated, source)]

    flush()
    return messages


def merge_bubble(
    prev_pairs,
    new_pairs,
    limit: int = 140,
    show_source: bool = True,
    separator: str = NL,
    max_pairs: int = 3,
    romanize: Romanize | None = None,
    source_first: bool = False,
    source_romanize: Romanize | None = None,
    lines: int = MAX_LINES,
):
    """把新句子接在「屏幕上那条」后面，判它接不接得上。

    VRChat 的 chatbox 只显示最新一条，一条三五个字的气泡是浪费：短句接连出现时，
    与其每句换一条，不如把下一条发成「上一条 + 新一句」，屏幕上看到的是同一条
    气泡在往下长。接不上就返回 (new_pairs, False)，调用方照旧开新条。
    """
    fresh = [(t, s) for t, s in new_pairs if (t or s)]
    if not prev_pairs or not fresh:
        return fresh, False
    if max_pairs and len(prev_pairs) + len(fresh) > max_pairs:
        return fresh, False
    merged = list(prev_pairs) + fresh
    if len(build_messages(merged, limit=limit, show_source=show_source,
                          separator=separator, romanize=romanize,
                          source_first=source_first, source_romanize=source_romanize,
                          lines=lines)) != 1:
        return fresh, False
    return merged, True
