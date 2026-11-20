"""把「原文 + 译文」切成符合 chatbox 长度限制的消息。

规则（按顺序执行）：
1. 先把段落按标点切成小句，逐句翻译，保证每条消息里译文和原文一一对应。
2. 再贪心地把相邻小句装进同一条消息，直到加下一句会超过 limit。
3. 若单条小句本身就超长，退化为按逗号、再按固定长度硬切。

VRChat chatbox 单条消息上限 144 字符（按 Unicode 码点计），默认 limit=140，
留出 4 个字符余量。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 中文与西文句末/句中标点，按「先切强停顿、再切弱停顿」的顺序使用
STRONG_BREAKS = "。！？!?；;…\n"
WEAK_BREAKS = "，,、：:"
QUOTES = "「」『』“”\"'`（）()【】[]"
NL = chr(10)

_SENTENCE_RE = re.compile(r"[^%s]*[%s]+|[^%s]+$" % (
    re.escape(STRONG_BREAKS), re.escape(STRONG_BREAKS), re.escape(STRONG_BREAKS),
))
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


def format_pair(translated: str, source: str, show_source: bool = True) -> str:
    """格式化成 "Hola (你好)"；两侧的句尾句号都抹掉。"""
    translated = strip_tail_period((translated or "").strip())
    source = strip_tail_period((source or "").strip().strip(QUOTES).strip())
    if not show_source or not source:
        return translated
    return f"{translated} ({source})"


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


def align_split(translated: str, source: str, limit: int = 140, show_source: bool = True):
    """一对超长的 (译文, 原文) 按片对齐切分，保证每片都带自己的原文。

    片数由较长的一侧决定，两侧按同样片数均分，因此每个片段里的译文与原文
    始终是同一部分的对应内容，不会出现「译文换了、原文还是整段」的错位。
    """
    if len(format_pair(translated, source, show_source)) <= limit:
        return [(translated, source)]

    budget = max(8, limit // 2 - 4)
    n = max(2, -(-max(len(translated), len(source)) // budget))
    src_parts = split_even(source, n, budget) if source else [""]
    tr_parts = split_even(translated, n, budget) if translated else [""]

    count = max(len(tr_parts), len(src_parts))
    pairs: list[tuple[str, str]] = []
    for i in range(count):
        t = tr_parts[i] if i < len(tr_parts) else ""
        src = src_parts[i] if i < len(src_parts) else ""
        if len(format_pair(t, src, show_source)) > limit:
            room = max(8, limit - (len(src) + 4 if src and show_source else 0))
            t = t[:room]
        pairs.append((t, src))
    return pairs


def build_messages(pairs, limit: int = 140, show_source: bool = True, separator: str = NL):
    """把 (译文, 原文) 序列装箱成若干条消息。

    贪心策略：能合并就合并，合并后超过 limit 就开新消息。译文与原文永不拆散。
    `separator` 是**句与句之间**放什么：默认换行（chatbox 里三句话分三行最清楚）。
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

    for translated, source in pairs:
        translated = (translated or "").strip()
        source = (source or "").strip()
        if not translated and not source:
            continue

        # 单条本身就超长：按片对齐切开，每片各带自己的原文
        aligned = align_split(translated, source, limit, show_source)
        if len(aligned) > 1:
            flush()
            for t, s in aligned:
                text = format_pair(t, s, show_source)[:limit]
                messages.append(Message(text=strip_tail_period(text), pairs=[(t, s)]))
            continue

        candidate_text = format_pair(translated, source, show_source)
        if len(candidate_text) > limit:  # 兜底：任何情况下都不得超出上限
            flush()
            messages.append(Message(text=candidate_text[:limit], pairs=[(translated, source)]))
            continue

        merged = (current.text + separator + candidate_text).strip() if current.text else candidate_text
        if len(merged) > limit:
            flush()
            current.text = candidate_text
            current_pairs = [(translated, source)]
        else:
            current.text = merged
            current_pairs = current_pairs + [(translated, source)]

    flush()
    return messages


def merge_bubble(
    prev_pairs,
    new_pairs,
    limit: int = 140,
    show_source: bool = True,
    separator: str = NL,
    max_pairs: int = 3,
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
                          separator=separator)) != 1:
        return fresh, False
    return merged, True
