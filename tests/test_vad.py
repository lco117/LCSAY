from __future__ import annotations

import wave

import numpy as np
import pytest

from lcsay.vad import (
    BLOCK_SAMPLES,
    SAMPLE_RATE,
    SileroVadModel,
    StreamSegmenter,
    VadConfig,
    default_model_path,
    trim_silence,
)


@pytest.fixture(scope="module")
def vad():
    path = default_model_path()
    if not path.is_file():
        pytest.skip("缺少内置 Silero VAD 模型")
    return SileroVadModel(path)


def test_silence_probability_is_low(vad):
    assert vad.probability(np.zeros(BLOCK_SAMPLES, dtype=np.float32)) < 0.2


def test_silence_produces_no_segment(vad):
    segmenter = StreamSegmenter(vad, VadConfig(min_silence_ms=300))
    segments = []
    for _ in range(80):
        segments += segmenter.feed(np.zeros(BLOCK_SAMPLES, dtype=np.float32))
    assert segments == []
    assert segmenter.flush() == []


def test_real_speech_is_segmented(vad, wav_path):
    if wav_path is None:
        pytest.skip("缺少测试音频")
    with wave.open(str(wav_path), "rb") as wav:
        rate = wav.getframerate()
        frames = wav.readframes(wav.getnframes())
    assert rate == SAMPLE_RATE
    pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0

    segmenter = StreamSegmenter(vad, VadConfig(min_silence_ms=300, max_speech_s=6.0))
    segments = []
    for i in range(0, len(pcm) - BLOCK_SAMPLES, BLOCK_SAMPLES):
        segments += segmenter.feed(pcm[i:i + BLOCK_SAMPLES])
    segments += segmenter.flush()
    assert segments, "6 秒真实语音应该至少切出一段"
    assert all(s.duration > 0.2 for s in segments)
    assert sum(s.duration for s in segments) <= len(pcm) / SAMPLE_RATE + 1.0


def test_trim_silence_keeps_speech(vad, wav_path):
    if wav_path is None:
        pytest.skip("缺少测试音频")
    with wave.open(str(wav_path), "rb") as wav:
        raw = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
        pcm = raw.astype(np.float32) / 32768.0
    padded = np.concatenate([np.zeros(SAMPLE_RATE, dtype=np.float32), pcm,
                             np.zeros(SAMPLE_RATE, dtype=np.float32)])
    trimmed = trim_silence(vad, padded)
    assert 0 < len(trimmed) <= len(padded)
    assert len(trimmed) < len(padded) - SAMPLE_RATE  # 至少去掉一部分静音
