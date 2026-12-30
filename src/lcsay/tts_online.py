"""在线语音：Edge TTS、Fish Audio 与 DeepSeek。**译文会发给对方服务器。**

几个函数都是生成器，边收边产出 (单声道 float32, 采样率)：能先放的先放。
Edge 用的是浏览器「大声朗读」的非官方接口，随时可能失效；Fish 和 DeepSeek 是官方 API，要自备 Key。
"""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Iterable, Iterator
from typing import Any

import numpy as np

from .i18n import tr
from .providers import error_detail, explain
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
FISH_MODEL_URL = "https://api.fish.audio/model/"
#: Fish 官方文档示例里用的声线：官方账号做的合成声音「Hannah」，不是克隆某个真人
FISH_REF_DEFAULT = "9a9cf47702da476aa4629e2506d4a857"
#: 第一个是默认：translate01 里实际用过的免费模型
FISH_MODELS = ("s2.1-pro-free", "s3-pro-free", "s3-pro")
FISH_KEY_ENV = ("FISHAUDIO_API_KEY", "FISH_API_KEY")

DEEPSEEK_URL = "https://api.deepseek.com/v1/tools/tts"
#: 存进设置的值就是接口的 voice_id；第一个是默认
DEEPSEEK_VOICES = (("stella", "海星（女声）"), ("tide", "暗潮（男声）"))
#: 官方列出来的 10 种（2026-12 核对）。接口没有语种参数，按文字自己认
DEEPSEEK_LANGS = frozenset({"zh", "yue", "en", "ja", "ko", "ms", "ar", "id", "th", "vi"})

KEEPALIVE_S = 60                            # httpx 默认 5 秒就断，两句话之间留不住

_REF = re.compile(r"[0-9a-fA-F]{32}")

_edge_cache: list[Voice] = []
_clients: dict[str, Any] = {}
_clients_lock = threading.Lock()
_via_local = False                          # 直连不通、走本地代理通了：之后直接走代理


def fish_ref(value: str) -> str:
    """认声线 ID，也认整条 fish.audio 链接；空着就用默认声线。"""
    text = (value or "").strip()
    found = _REF.search(text)
    return found.group(0).lower() if found else (text or FISH_REF_DEFAULT)


def fish_key(configured: str) -> str:
    """设置里填的优先；没填就读环境变量。"""
    return (configured or "").strip() or env_key(FISH_KEY_ENV)


def env_key(names: tuple[str, ...]) -> str:
    """环境变量里的密钥（用户级变量改完不用重启电脑也读得到）；没有是空串。"""
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            for name in names:
                try:
                    value = str(winreg.QueryValueEx(key, name)[0]).strip()
                except OSError:
                    continue
                if value:
                    return value
    except (ImportError, OSError):
        pass
    return ""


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
    """连接留着复用：每句重新握手要多花几百毫秒。没指定代理时认系统和环境变量里的。"""
    import httpx

    with _clients_lock:
        if proxy not in _clients:
            _clients[proxy] = httpx.Client(
                proxy=proxy or None, trust_env=not proxy,
                limits=httpx.Limits(keepalive_expiry=KEEPALIVE_S),
                timeout=httpx.Timeout(READ_S, connect=CONNECT_S))
        return _clients[proxy]


def fish_title(ref: str, key: str, proxy: str = "", client: Any = None) -> str:
    """声线在 Fish 上的名字；任何失败都返回空串（只是用来省得用户自己起名）。"""
    key = fish_key(key)
    ref = fish_ref(ref)
    if not key or not _REF.fullmatch(ref):
        return ""
    try:
        reply = (client or _client(proxy)).get(
            FISH_MODEL_URL + ref, headers={"Authorization": f"Bearer {key}"})
        if reply.status_code != 200:
            return ""
        return " ".join(str(reply.json().get("title") or "").split())
    except Exception as exc:                    # noqa: BLE001
        log.info("取 Fish 声线名字失败：%s", exc)
        return ""


def stream_fish(text: str, key: str, ref: str, model: str, rate: float = 1.0,
                proxy: str = "", language: str = "", local_proxy: str = "",
                client: Any = None) -> Iterator[tuple[np.ndarray, int]]:
    """`local_proxy`：没开代理又连不上时再试一次的本机代理地址。"""
    import httpx

    global _via_local
    key = fish_key(key)
    if not key:
        raise RuntimeError("没填 Fish Audio 的 API Key")
    model = model if model in FISH_MODELS else FISH_MODELS[0]
    body: dict[str, Any] = {
        "text": text, "reference_id": fish_ref(ref), "format": "pcm", "sample_rate": RATE,
        "latency": "balanced", "normalize": True, "prosody": {"speed": rate},
    }
    if language:
        body["language"] = language.lower()     # 只影响数字、日期怎么念
    headers = {"Authorization": f"Bearer {key}", "model": model}
    use = proxy or (local_proxy if _via_local else "")
    sent = False
    for attempt in (1, 2):
        try:
            for pcm in _fish_once(client or _client(use), body, headers):
                sent = True
                yield pcm, RATE
            if use and use == local_proxy:
                _via_local = True
            if not sent:
                raise RuntimeError("Fish Audio 返回了空音频")
            return
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            if attempt == 2 or proxy or not local_proxy:
                raise RuntimeError("连不上 Fish Audio，请在「翻译服务」页开启代理") from exc
            use = "" if use else local_proxy
            _via_local = False
        except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError):
            if attempt == 2 or sent:            # 留着的连接被对端掐了才值得重来
                raise


def _fish_once(client: Any, body: dict, headers: dict) -> Iterator[np.ndarray]:
    with client.stream("POST", FISH_URL, json=body, headers=headers) as reply:
        if reply.status_code != 200:
            reply.read()
            reason = {401: "API Key 无效", 402: "账户余额不足"}.get(reply.status_code, "")
            raise RuntimeError(f"Fish Audio {reply.status_code} {reason}".strip())
        yield from _samples(reply.iter_bytes())


def _samples(chunks: Iterable[bytes]) -> Iterator[np.ndarray]:
    """16 位 PCM 的字节流 → float32；一个采样可能被切在两块里。"""
    rest = b""
    for chunk in chunks:
        data = rest + chunk
        even = len(data) - len(data) % 2
        data, rest = data[:even], data[even:]
        if data:
            yield np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0


def deepseek_speaks(target: str) -> bool:
    return (target or "").lower().split("-")[0] in DEEPSEEK_LANGS


def stream_deepseek(text: str, key: str, voice: str, target: str = "", proxy: str = "",
                    client: Any = None) -> Iterator[tuple[np.ndarray, int]]:
    """接口不能调语速。音频放到一半断了要当失败，由调用方处理。"""
    import httpx

    if target and not deepseek_speaks(target):
        raise RuntimeError(tr("DeepSeek 不会说这种语言"))
    key = (key or "").strip()
    if not key:
        raise RuntimeError(tr("没填 DeepSeek 的 API Key"))
    names = [value for value, _label in DEEPSEEK_VOICES]
    body = {"text": text, "voice_id": voice if voice in names else names[0], "format": "pcm"}
    sent = False
    for attempt in (1, 2):
        try:
            with (client or _client(proxy)).stream(
                    "POST", DEEPSEEK_URL, json=body,
                    headers={"Authorization": f"Bearer {key}"}) as reply:
                if reply.status_code != 200:
                    reply.read()
                    detail = error_detail(reply.text)
                    if "content exists risk" in detail.lower():
                        raise RuntimeError(tr("这句没通过 DeepSeek 的内容审核"))
                    raise RuntimeError("DeepSeek " + explain(reply.status_code, detail, key))
                for pcm in _samples(reply.iter_bytes()):
                    sent = True
                    yield pcm, RATE
            if not sent:
                raise RuntimeError(tr("DeepSeek 返回了空音频"))
            return
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise RuntimeError(tr("连不上 DeepSeek")) from exc
        except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError):
            if attempt == 2 or sent:            # 留着的连接被对端掐了才值得重来
                raise
