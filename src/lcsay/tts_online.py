"""在线语音：Edge TTS 与 Fish Audio。**译文会发给对方服务器。**

两个函数都是生成器，边收边产出 (单声道 float32, 采样率)：能先放的先放。
Edge 用的是浏览器「大声朗读」的非官方接口，随时可能失效；Fish 是官方 API，要自备 Key。
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Iterator
from typing import Any

import numpy as np

from .tts_voices import Voice, trim_edges

log = logging.getLogger("tts.online")

RATE = 24000
CONNECT_S = 5
READ_S = 15

#: 目标语言 -> 默认的 Edge 声音；表里没有的语言现查一次声音列表
EDGE_VOICES = {
    "zh": "zh-CN-XiaoxiaoNeural", "zh-hant": "zh-TW-HsiaoChenNeural",
    "yue": "zh-HK-HiuMaanNeural", "en": "en-US-EmmaMultilingualNeural",
    "ja": "ja-JP-NanamiNeural", "ko": "ko-KR-SunHiNeural", "de": "de-DE-KatjaNeural",
    "es": "es-ES-ElviraNeural", "ru": "ru-RU-SvetlanaNeural", "fr": "fr-FR-DeniseNeural",
}

FISH_URL = "https://api.fish.audio/v1/tts"
#: Fish 官方文档示例里用的声线：官方账号做的合成声音「Hannah」，不是克隆某个真人
FISH_REF_DEFAULT = "9a9cf47702da476aa4629e2506d4a857"
FISH_MODELS = ("s3-pro-free", "s3-pro")     # 前者免费（有公平使用限制）

_REF = re.compile(r"[0-9a-fA-F]{32}")

_edge_cache: list[Voice] = []
_clients: dict[str, Any] = {}
_clients_lock = threading.Lock()


def fish_ref(value: str) -> str:
    """认声线 ID，也认整条 fish.audio 链接；空着就用默认声线。"""
    text = (value or "").strip()
    found = _REF.search(text)
    return found.group(0).lower() if found else (text or FISH_REF_DEFAULT)


def edge_rate(rate: float) -> str:
    return f"{round((rate - 1.0) * 100):+d}%"


def edge_voices(proxy: str = "") -> list[Voice]:
    """联网取一次声音列表（之后用缓存）。取不到返回空。"""
    if not _edge_cache:
        import asyncio

        import edge_tts

        try:
            found = asyncio.run(edge_tts.list_voices(proxy=proxy or None))
        except Exception as exc:  # noqa: BLE001
            log.info("取 Edge 声音列表失败：%s", type(exc).__name__)
            return []
        _edge_cache[:] = sorted(
            (Voice(v["ShortName"], v["ShortName"], v["Locale"]) for v in found),
            key=lambda v: v.id)
    return list(_edge_cache)


def edge_voice_for(target: str, wanted: str = "", proxy: str = "") -> str:
    """指定的声音语言对得上才用；否则按目标语言挑。没有就返回空串。"""
    code = (target or "").lower()
    family = "zh" if code in ("yue", "zh-hant") else code.split("-")[0]
    if wanted and wanted.lower().split("-")[0] == family:
        return wanted
    if code in EDGE_VOICES or family in EDGE_VOICES:
        return EDGE_VOICES.get(code) or EDGE_VOICES[family]
    return next((v.id for v in edge_voices(proxy)
                 if v.lang.lower().split("-")[0] == family), "")


def stream_edge(text: str, voice: str, rate: float = 1.0,
                proxy: str = "") -> Iterator[tuple[np.ndarray, int]]:
    """Edge 只给 MP3，收齐了再解码，一次产出。"""
    import asyncio

    import edge_tts
    import miniaudio

    async def fetch() -> bytes:
        talk = edge_tts.Communicate(text, voice, rate=edge_rate(rate), proxy=proxy or None,
                                    connect_timeout=CONNECT_S, receive_timeout=READ_S,
                                    max_retries=0)
        data = bytearray()
        async for message in talk.stream():
            if message["type"] == "audio":
                data += message["data"]
        return bytes(data)

    data = asyncio.run(fetch())
    if not data:
        raise RuntimeError("Edge 没有返回声音")
    decoded = miniaudio.decode(data, nchannels=1, sample_rate=RATE)
    pcm = np.frombuffer(decoded.samples, dtype=np.int16).astype(np.float32) / 32768.0
    yield trim_edges(pcm, RATE), RATE


def _client(proxy: str) -> Any:
    """连接留着复用：每句重新握手要多花几百毫秒。"""
    import httpx

    with _clients_lock:
        if proxy not in _clients:
            _clients[proxy] = httpx.Client(
                proxy=proxy or None, trust_env=False,
                timeout=httpx.Timeout(READ_S, connect=CONNECT_S))
        return _clients[proxy]


def stream_fish(text: str, key: str, ref: str, model: str, rate: float = 1.0,
                proxy: str = "", client: Any = None) -> Iterator[tuple[np.ndarray, int]]:
    if not (key or "").strip():
        raise RuntimeError("没填 Fish Audio 的 API Key")
    model = model if model in FISH_MODELS else FISH_MODELS[0]
    body = {
        "text": text, "reference_id": fish_ref(ref), "format": "pcm", "sample_rate": RATE,
        # 最低延迟档免费模型用不了
        "latency": "balanced" if model.endswith("-free") else "low",
        "prosody": {"speed": rate},
    }
    headers = {"Authorization": f"Bearer {key.strip()}", "model": model}
    with (client or _client(proxy)).stream("POST", FISH_URL, json=body, headers=headers) as reply:
        if reply.status_code != 200:
            reply.read()
            reason = {401: "API Key 无效", 402: "账户余额不足"}.get(reply.status_code, "")
            raise RuntimeError(f"Fish Audio {reply.status_code} {reason}".strip())
        rest = b""
        for chunk in reply.iter_bytes():
            data = rest + chunk
            even = len(data) - len(data) % 2
            data, rest = data[:even], data[even:]
            if data:
                yield np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0, RATE
