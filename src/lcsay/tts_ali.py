"""阿里云百炼的在线朗读（Qwen-Audio-TTS）。**译文会发给阿里云。**

协议和 `cloud_asr.FunConnection` 是同一套：run-task → 等 task-started → continue-task 送文本 →
finish-task，声音走二进制帧，边合成边到。读完一句连接留着，下一句接着用。
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import numpy as np

from .cloud_asr import ALI_HOSTS, AliConnection, refusal
from .edge_asr import Refused, WebSocket
from .i18n import tr
from .tts_online import CONNECT_S, RATE, READ_S, _samples, env_key

log = logging.getLogger("tts.ali")

FLASH, PLUS = "qwen-audio-3.1-tts-flash", "qwen-audio-3.1-tts-plus"
MODELS = (FLASH, PLUS)
KEY_ENV = ("DASHSCOPE_API_KEY",)
#: 两个模型都有的四个声音，换模型不用重选
VOICES = (("longanhuan_v3.1", "龙安欢（女声，活泼）"),
          ("longanlingxin_v3.1", "龙安灵心（女声，温柔）"),
          ("longanfengyue_v3.1", "龙安风悦（女声，自然）"),
          ("xunanchuan_v3.1", "许南川（男声）"))

#: 上面四个声音用 Flash 时会说的语言 → language_hints（空 = 不用指定）
SHARED_LANGS = {"zh": "", "en": "", "yue": "zh-yue", "ja": "ja", "ko": "ko", "fr": "fr",
                "de": "de", "pt": "pt", "it": "it", "vi": "vi", "id": "id"}
#: 官方只写明 Plus 会说中文和英语；别的语言换 Flash 读
PLUS_LANGS = frozenset({"zh", "en"})
#: 其余语言各有一个专门的声音，只在 Flash 里有
NATIVE = {
    "bg": "zora", "nl": "linde", "hu": "hajnal", "ro": "senin", "da": "birk", "hr": "lipa",
    "el": "avgi", "cs": "jitrenka", "nn": "solglimt", "sv": "glimma", "hi": "svar", "sk": "iskra",
    "fi": "aava", "ur": "sahar", "sr": "jasna", "lt": "ausra", "lv": "rasa", "tr": "deniz",
    "fa": "ava", "he": "or", "mn": "ayalguu", "sl": "zarja", "az": "ishiq", "pl": "zorza",
    "ca": "alba", "km": "romduol", "lo": "dao", "ka": "tsiskari", "af": "lente", "ne": "kiran",
    "be": "zorka", "ml": "nilaav", "lb": "staer", "sq": "drita", "ta": "nila", "si": "aruna",
    "te": "vennela", "et": "sade", "ceb": "bituon", "bs": "vedrina", "my": "layaung",
    "hy": "luys", "la": "lumen", "is": "birta", "mt": "zerniq", "sw": "nuru", "kk": "arai",
    "uk": "zoria", "ru": "veter", "es": "albor", "ar": "naseem", "ms": "bayu", "th": "sailom",
    "tl": "hiraya",
}
_SAME = {"no": "nn", "nb": "nn", "fil": "tl", "iw": "he"}


def choose(model: str, voice: str, target: str) -> tuple[str, str, str]:
    """这种语言实际用的 (模型, 声音, language_hints)；不会说就抛错，由调用方换系统语音。"""
    code = (target or "zh").lower().split("-")[0]
    code = _SAME.get(code, code)
    if code in SHARED_LANGS:
        names = [value for value, _label in VOICES]
        return (PLUS if model == PLUS and code in PLUS_LANGS else FLASH,
                voice if voice in names else names[0], SHARED_LANGS[code])
    if code in NATIVE:
        return FLASH, f"{FLASH}-{NATIVE[code]}_{code}", ""
    raise RuntimeError(tr("阿里云百炼不会说这种语言"))


class _Connection(AliConnection):
    def say(self, text: str, model: str, voice: str, hint: str,
            rate: float) -> Iterator[np.ndarray]:
        task = uuid.uuid4().hex
        parameters: dict[str, Any] = {
            "text_type": "PlainText", "voice": voice, "format": "pcm", "sample_rate": RATE,
            "rate": round(min(2.0, max(0.5, rate)), 2)}
        if hint:
            parameters["language_hints"] = [hint]

        def command(action: str, payload: dict) -> None:
            self._json({"header": {"action": action, "task_id": task, "streaming": "duplex"},
                        "payload": payload})

        def audio() -> Iterator[bytes]:
            deadline = time.monotonic() + READ_S
            while True:
                raw = self.ws.recv(deadline - time.monotonic())
                if isinstance(raw, bytes):
                    deadline = time.monotonic() + READ_S
                    yield raw
                    continue
                header = json.loads(raw).get("header") or {}
                if header.get("task_id") != task:
                    continue
                kind = header.get("event")
                if kind == "task-started":
                    command("continue-task", {"input": {"text": text}})
                    command("finish-task", {"input": {}})
                elif kind == "task-finished":
                    return
                elif kind == "task-failed":
                    raise refusal(str(header.get("error_code") or ""),
                                  str(header.get("error_message") or ""))

        command("run-task", {
            "task_group": "audio", "task": "tts", "function": "SpeechSynthesizer",
            "model": model, "parameters": parameters, "input": {}})
        yield from _samples(audio())


class AliVoice:
    """只在朗读线程里用，不加锁。"""

    def __init__(self, connect: Callable[..., Any] = WebSocket) -> None:
        self._connect = connect
        self._link: _Connection | None = None
        self._where: tuple[str, str, str] = ("", "", "")

    def stream(self, text: str, key: str, region: str, model: str, voice: str, rate: float = 1.0,
               target: str = "", proxy: str = "") -> Iterator[tuple[np.ndarray, int]]:
        model, voice, hint = choose(model, voice, target)
        key = key or env_key(KEY_ENV)
        if not key:
            raise RuntimeError(tr("没填阿里云百炼的 API Key"))
        where = (key, region, proxy)
        for attempt in (1, 2):
            link = self._link
            kept = link is not None and self._where == where and link.ws.alive()
            sent = done = False
            try:
                if link is None or not kept:
                    self.close()
                    link = self._link = self._open(*where)
                    self._where = where
                for pcm in link.say(text, model, voice, hint, rate):
                    sent = True
                    yield pcm, RATE
                done = True
            except Refused as exc:
                raise RuntimeError(tr("阿里云百炼：{err}", err=str(exc))) from exc
            except TimeoutError as exc:
                raise RuntimeError(tr("阿里云百炼太久没有回应")) from exc
            except OSError as exc:
                if attempt == 2 or sent or not kept:    # 留着的连接被对端掐了才值得重来
                    raise RuntimeError(tr("连不上阿里云百炼")) from exc
                continue
            finally:
                if not done:                    # 失败，或中途按了停止：这条连接上还有剩的声音
                    self.close()
            if not sent:
                raise RuntimeError(tr("阿里云百炼返回了空音频"))
            return

    def _open(self, key: str, region: str, proxy: str) -> _Connection:
        host = ALI_HOSTS.get(region, ALI_HOSTS["cn"])
        return _Connection(f"wss://{host}/api-ws/v1/inference", key,
                           lambda url, headers: self._connect(
                               url, headers, timeout=CONNECT_S, proxy=proxy))

    def close(self) -> None:
        link, self._link = self._link, None
        if link is not None:
            link.ws.close()
