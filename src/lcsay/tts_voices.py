"""Windows 自带语音：列语音、把一句话合成成 PCM。全部在本机，不联网。

走 WinRT 的 `Windows.Media.SpeechSynthesis`，系统「语音」里装了什么这里就有什么。
以后接别的引擎时，只要同样提供 `list_voices` / `synthesize` 两个函数。
"""

from __future__ import annotations

import asyncio
import io
import logging
import wave
from typing import NamedTuple

import numpy as np

log = logging.getLogger("tts")


class Voice(NamedTuple):
    id: str
    name: str
    lang: str           # BCP-47，如 ja-JP


def list_voices() -> list[Voice]:
    try:
        from winrt.windows.media.speechsynthesis import SpeechSynthesizer

        return sorted((Voice(v.id, v.display_name, v.language)
                       for v in SpeechSynthesizer.all_voices),
                      key=lambda v: (v.lang, v.name))
    except Exception as exc:  # noqa: BLE001 - 系统裁掉了语音组件也不能拖垮软件
        log.warning("读不到系统语音：%s", exc)
        return []


def pick_voice(voices: list[Voice], target: str, wanted: str = "") -> Voice | None:
    """这个目标语言该用哪个声音。指定的声音只在语言对得上时用。"""
    code = (target or "").lower()
    regions: tuple[str, ...] = ()
    if code in ("zh-hant", "yue"):
        regions = ("zh-hk", "zh-tw") if code == "yue" else ("zh-tw", "zh-hk")
    elif code == "zh":
        regions = ("zh-cn",)
    family = "zh" if code == "yue" else code.split("-")[0]
    usable = [v for v in voices if v.lang.lower().split("-")[0] == family]
    chosen = next((v for v in usable if v.id == wanted), None)
    if chosen is not None:
        return chosen
    for region in regions:
        for voice in usable:
            if voice.lang.lower() == region:
                return voice
    return usable[0] if usable else None


async def _render(text: str, voice_id: str, rate: float) -> bytes:
    from winrt.windows.media.speechsynthesis import SpeechSynthesizer
    from winrt.windows.storage.streams import DataReader

    synth = SpeechSynthesizer()
    for voice in SpeechSynthesizer.all_voices:
        if voice.id == voice_id:
            synth.voice = voice
            break
    synth.options.speaking_rate = rate
    stream = await synth.synthesize_text_to_stream_async(text)
    reader = DataReader(stream.get_input_stream_at(0))
    size = stream.size
    await reader.load_async(size)
    data = bytearray(size)
    reader.read_bytes(data)
    return bytes(data)


def decode_wav(data: bytes) -> tuple[np.ndarray, int]:
    """16-bit WAV -> (单声道 float32, 采样率)。"""
    with wave.open(io.BytesIO(data)) as handle:
        rate, channels = handle.getframerate(), handle.getnchannels()
        pcm = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2")
    mono = pcm.reshape(-1, channels).mean(axis=1) if channels > 1 else pcm
    return np.asarray(mono, dtype=np.float32) / 32768.0, rate


def trim_edges(pcm: np.ndarray, rate: int) -> np.ndarray:
    """系统语音前面约 0.15 秒、后面约 0.8 秒是静音：裁掉，开口更快，句子也接得紧。"""
    loud = np.nonzero(np.abs(pcm) > 0.005)[0]
    if not len(loud):
        return pcm[:0]
    start = max(0, int(loud[0]) - rate // 50)
    return pcm[start:int(loud[-1]) + rate * 3 // 20]


def synthesize(text: str, voice_id: str, rate: float = 1.0) -> tuple[np.ndarray, int]:
    """阻塞合成一句（一句话约 0.1~0.2 秒）。只在朗读线程里调。"""
    pcm, sample_rate = decode_wav(asyncio.run(_render(text, voice_id, rate)))
    return trim_edges(pcm, sample_rate), sample_rate
