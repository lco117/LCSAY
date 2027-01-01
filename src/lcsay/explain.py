"""让翻译用的大模型多做两件事：讲解一句外语、把一场会话写成要点。

用的就是用户选的那个翻译服务，不会悄悄发给别家；DeepL 这类只会翻译的服务做不了，直接说明。
提示词在默认模型上用中英日韩四种界面语言试过。它讲语法和读音常出错，所以只讲意思、用词和语气。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from .settings import ENGINE_INDEX, ENGINE_OPENAI
from .slang import known
from .translator import llm_config
from .translator_llm import LLMTranslator, TranslatorError

#: 界面语言 → (讲解提示词里的叫法, 总结提示词里的叫法)
LANGS = {"zh": ("简体中文", "Simplified Chinese"), "en": ("English", "English"),
         "ja": ("日本語", "Japanese"), "ko": ("한국어", "Korean"), "ru": ("русский", "Russian"),
         "de": ("Deutsch", "German"), "es": ("español", "Spanish")}

#: 一次总结最多放这么多字的聊天记录：再长模型会漏掉前面的
PART_CHARS = 3000
#: 最多分几段。照每段三四秒算，全跑完一分多钟
MAX_PARTS = 24
MAX_TOKENS = 900
TIMEOUT_S = 45.0
#: 一段里不到这么多句，要点就少写两条：不然会变成逐句翻译
FEW_LINES = 16
#: 太长的一句先截断，免得一句占满一段
LINE_CHARS = 400

EXPLAIN = (
    "你在帮一个正在和外国人聊天的人看懂对方的话。用{lang}写，不用别的语言，不用Markdown。\n"
    "第一行：这句话整体是什么意思。\n"
    "接着每行一个这句话里的词或短语，格式“词：意思”，只挑不好懂的，最多4个。\n"
    "最后一行：说话人的语气。\n"
    "词的意思按它在这句话里的用法写；网络俚语写真正的意思，不要按字面写。\n"
    "不讲语法，不写读音，拿不准的不写。")

SUMMARY = (
    "Below is a chat log. Each line starts with the speaker's label: Me, P1, P2… Write a report "
    "about it in {lang}: {count} bullet points, one per line, starting with '- '. The subject of "
    "every sentence must be a label (for example: 'P1 …', 'Me …'). Merge related lines; do not "
    "translate line by line. Cover what was talked about, plans made (who, when, where), and "
    "names or things worth remembering. Only use what is in the log.")


class CannotAsk(TranslatorError):
    """选的翻译服务只会翻译。"""


class Stopped(Exception):
    """用户关掉了窗口。"""


@dataclass(frozen=True)
class Talk:
    ts: float
    who: str                    # "" = 我；其余是名字或编号，发出去前换成 P1、P2
    text: str
    named: bool = True          # False = 没认出是谁，`who` 只是「对方」这样的叫法


@dataclass(frozen=True)
class Part:
    """一段时间里聊了什么。"""

    start: float
    stop: float
    text: str


def can_ask(settings: Any) -> bool:
    """本机翻译模型和 DeepL 之类只会翻译。"""
    return settings.engine in (ENGINE_INDEX, ENGINE_OPENAI)


def tidy(text: str) -> str:
    """去掉 Markdown 记号、照抄的格式说明和多余空行。"""
    lines = []
    for raw in text.replace("**", "").replace("`", "").splitlines():
        line = re.sub(r"^#+\s*", "", raw.strip())
        line = re.sub(r"^(?:原词|词)[：:]\s*(?=\S.*[：:])", "", line)
        line = re.sub(r"[：:]\s*意思[：:]\s*", "：", line)
        line = re.sub(r"^(?:这|整)句话(?:整体)?(?:是什么)?(?:的)?意思(?:是)?[：:]\s*", "", line)
        line = re.sub(r"^[*•·]\s+", "- ", line)
        if line and line not in ("词：意思", "原词：意思"):
            lines.append(line)
    return "\n".join(dict.fromkeys(lines))      # 小模型偶尔把同一行写两遍


class Asker:
    """建一次用完就关。会阻塞（联网），在后台线程里调。"""

    def __init__(self, settings: Any) -> None:
        if not can_ask(settings):
            raise CannotAsk(settings.engine)
        self._model = LLMTranslator(replace(llm_config(settings), style="", timeout=TIMEOUT_S,
                                            max_tokens=MAX_TOKENS))

    def close(self) -> None:
        self._model.close()

    def explain(self, text: str, lang: str) -> str:
        name = LANGS.get(lang, LANGS["en"])[0]
        text = text.strip()[:LINE_CHARS]
        system = EXPLAIN.replace("{lang}", name)
        slang = known(text)
        if slang:
            system += "\n这句话里这些说法的确切意思（用上面要求的语言写出来）：" + "；".join(
                f"{word} = {meaning}" for word, meaning in slang)
        return tidy(self._model.ask(system, text))

    def summarize(self, talks: Sequence[Talk], lang: str, me: str,
                  progress: Callable[[int, int], None] = lambda _done, _all: None,
                  stopped: Callable[[], bool] = lambda: False) -> list[Part]:
        """按时间切成几段分别总结。名字不发出去：换成 P1、P2，拿到结果再换回来。"""
        name = LANGS.get(lang, LANGS["en"])[1]
        system = SUMMARY.replace("{lang}", name)
        codes, chunks = _anonymous(talks)
        out = []
        for number, chunk in enumerate(chunks):
            if stopped():
                raise Stopped
            progress(number, len(chunks))
            body = "\n".join(line for _ts, line in chunk)
            count = "2 to 3" if len(chunk) < FEW_LINES else "3 to 5"
            text = tidy(self._model.ask(system.replace("{count}", count), body))
            if text:
                out.append(Part(chunk[0][0], chunk[-1][0], _named(text, codes, me)))
        return out


def _anonymous(talks: Sequence[Talk]) -> tuple[dict[str, str], list[list[tuple[float, str]]]]:
    """(代号 → 名字, 分好段的「代号：话」)。话里提到的名字也一起换掉。"""
    codes: dict[str, str] = {}
    for talk in talks:
        if talk.who and talk.who not in codes:
            codes[talk.who] = f"P{len(codes) + 1}"
    # 长的先换：「小明明」里有「小明」。单个字的名字容易误伤普通的字，不在话里换
    names = {talk.who for talk in talks if talk.named and len(talk.who) > 1}
    inside = sorted(names, key=len, reverse=True)
    pattern = re.compile("|".join(map(re.escape, inside)), re.IGNORECASE) if inside else None
    folded = {who.casefold(): code for who, code in codes.items()}
    chunks: list[list[tuple[float, str]]] = []
    size = PART_CHARS
    for talk in talks:
        text = " ".join(talk.text.split())[:LINE_CHARS]
        if not text:
            continue
        if pattern is not None:
            text = pattern.sub(lambda m: folded.get(m.group().casefold(), m.group()), text)
        line = f"{codes[talk.who] if talk.who else 'Me'}: {text}"
        if size + len(line) > PART_CHARS:
            chunks.append([])
            size = 0
        chunks[-1].append((talk.ts, line))
        size += len(line) + 1
    return {code: who for who, code in codes.items()}, chunks[-MAX_PARTS:]


def _named(text: str, codes: dict[str, str], me: str) -> str:
    cjk = r"[\u3000-\u9fff，。；]"               # 中日文里代号两边的空格，换成名字后是多余的
    text = re.sub(rf"(?<={cjk}) (?=P\d)|(?<![A-Za-z0-9])(P\d+) (?={cjk})", r"\1", text)
    text = re.sub(r"(?<![A-Za-z0-9])P(\d+)(?!\d)",
                  lambda m: codes.get(m.group(), m.group()), text)
    return re.sub(r"(?<![A-Za-z])Me(?![A-Za-z])", lambda _m: me, text)
