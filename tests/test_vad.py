from __future__ import annotations

import wave

import numpy as np
import pytest

from lcsay.vad import (
    BLOCK_SAMPLES,
    SAMPLE_RATE,
    SharedVad,
    SileroVadModel,
    StreamSegmenter,
    VadConfig,
    VadReader,
    default_model_path,
    speech_span,
    trim_silence,
)


@pytest.fixture(scope="module")
def vad():
    path = default_model_path()
    if not path.is_file():
        pytest.skip("缺少内置 Silero VAD 模型")
    return SileroVadModel(path)


class _Counting:
    def __init__(self):
        self.runs = self.resets = 0

    def reset(self):
        self.resets += 1

    def probability(self, block):
        self.runs += 1
        return float(abs(block).max())


def test_shared_vad_answers_from_what_was_already_heard(monkeypatch):
    model, own = _Counting(), _Counting()
    monkeypatch.setattr("lcsay.vad.SileroVadModel", lambda _path: own)
    shared = SharedVad(model)
    sound = np.random.default_rng(1).uniform(-0.5, 0.5, 8 * BLOCK_SAMPLES).astype(np.float32)
    blocks = sound.reshape(-1, BLOCK_SAMPLES)
    heard = [shared.hear(block) for block in blocks]
    reader = VadReader(shared)
    reader.reset()                                  # 别处从头数，不影响已经判好的
    assert [reader.probability(block) for block in blocks[2:]] == heard[2:]
    assert model.runs == 8 and own.runs == 0
    reader.probability(sound[100:100 + BLOCK_SAMPLES])      # 没对齐的块：自己算
    assert own.runs == 1
    assert reader.probability(np.zeros(BLOCK_SAMPLES, dtype=np.float32)) == 0.0
    assert own.runs == 1


def test_shared_vad_forgets_the_oldest_and_skips_silence():
    model = _Counting()
    shared = SharedVad(model)
    shared.KEEP = 3
    blocks = [np.full(BLOCK_SAMPLES, 0.1 * (i + 1), dtype=np.float32) for i in range(5)]
    for block in blocks:
        shared.hear(block)
    assert shared.recall(blocks[0]) is None and shared.recall(blocks[-1]) is not None
    for _ in range(4):
        assert shared.hear(np.zeros(BLOCK_SAMPLES, dtype=np.float32)) == 0.0
    assert model.runs == 5 and model.resets == 1


def test_trimmed_audio_keeps_the_block_grid():
    sound = np.zeros(20 * BLOCK_SAMPLES, dtype=np.float32)
    sound[8 * BLOCK_SAMPLES:12 * BLOCK_SAMPLES] = np.arange(4 * BLOCK_SAMPLES) + 1
    trimmed = trim_silence(_Counting(), sound)
    start = int(np.argmax(trimmed == 1.0))
    assert start % BLOCK_SAMPLES == 0 and len(trimmed) % BLOCK_SAMPLES == 0


def test_speech_span_needs_enough_speech():
    sound = np.zeros(20 * BLOCK_SAMPLES, dtype=np.float32)
    assert speech_span(_Counting(), sound) is None
    sound[8 * BLOCK_SAMPLES:10 * BLOCK_SAMPLES] = 1.0           # 64 毫秒
    assert speech_span(_Counting(), sound) == (4 * BLOCK_SAMPLES, 14 * BLOCK_SAMPLES)
    assert speech_span(_Counting(), sound, min_speech_ms=250.0) is None
    assert trim_silence(_Counting(), np.zeros(5000, np.float32)).size == 5000    # 没人声：原样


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
