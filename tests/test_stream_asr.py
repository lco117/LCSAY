from __future__ import annotations

import numpy as np

from lcsay.stream_asr import RollingConfig, RollingStreamASR, longest_common_prefix


class ScriptedAsr:
    """按调用次数返回递增前缀，模拟「越说越长」的识别结果。"""

    def __init__(self, texts: list[str]) -> None:
        self.texts = texts
        self.n = 0

    def try_transcribe(self, pcm):
        text = self.texts[min(self.n, len(self.texts) - 1)]
        self.n += 1

        class R:
            pass

        r = R()
        r.text = text
        return r


def test_longest_common_prefix():
    assert longest_common_prefix("今天天气", "今天天气不错") == "今天天气"
    assert longest_common_prefix("abc", "xyz") == ""
    assert longest_common_prefix("", "abc") == ""


def test_partial_splits_stable_and_tentative():
    asr = ScriptedAsr(["今天", "今天天气", "今天天气不错"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=100, min_decode_ms=100))
    parts: list[tuple[str, str]] = []
    rolling.on_partial = lambda s, t: parts.append((s, t))
    # 18 × 32 ms ≈ 576 ms 人声：既要越过 MIN_VOICED_MS(250 ms) 的闸，
    # 也要够跑满三次解码（前 250 ms 不解码）。
    for _ in range(18):
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    assert parts
    stable, tentative = parts[-1]
    assert stable + tentative == "今天天气不错"
    assert stable.startswith("今天天气")


def test_silence_finalizes_sentence():
    asr = ScriptedAsr(["你好世界"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=100, min_decode_ms=100))
    finals: list[str] = []
    rolling.on_final = finals.append
    for _ in range(8):
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    rolling.poll(np.zeros(512 * 20, dtype=np.float32))
    assert finals == ["你好世界"]
    assert rolling.hypothesis == ""


def test_silence_threshold_is_honoured():
    """阈值是硬指标：不到 500 ms 静音不许定稿，到了才封句。"""
    asr = ScriptedAsr(["你好世界"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=50,
                                                  min_decode_ms=50,
                                                  min_silence_ms=500))
    finals: list[str] = []
    rolling.on_final = finals.append
    for _ in range(10):                                     # 320 ms 人声，越过 250 ms 闸
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    for _ in range(12):                                     # 累计 384 ms 静音
        rolling.poll(np.zeros(512, dtype=np.float32))
    assert finals == []
    for _ in range(4):                                      # 累计 512 ms，越线
        rolling.poll(np.zeros(512, dtype=np.float32))
    assert finals == ["你好世界"]


def test_pure_silence_never_finalizes():
    """一直没人说话：不许解码、不许定稿。

    这是「什么都没说却一直冒『嗯。』」的回归测试 —— 模型对纯静音会幻觉出
    单个字的词，以前它在静音达标时照样解码并投递。
    """
    asr = ScriptedAsr(["嗯。"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=50,
                                                  min_decode_ms=50,
                                                  min_silence_ms=300))
    finals: list[str] = []
    partials: list[tuple[str, str]] = []
    rolling.on_final = finals.append
    rolling.on_partial = lambda s, t: partials.append((s, t))
    for _ in range(60):                     # 60 × 32 ms ≈ 1.9 s 纯静音
        rolling.poll(np.zeros(512, dtype=np.float32))
    assert finals == []
    assert partials == []
    assert asr.n == 0                       # 一次都没送进模型
    assert rolling.hypothesis == ""


def test_short_blip_is_not_a_sentence():
    """一声咳嗽（< 250 ms）之后安静下来：不算一句，不投递。"""
    asr = ScriptedAsr(["嗯。"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=50,
                                                  min_decode_ms=50,
                                                  min_silence_ms=300))
    finals: list[str] = []
    rolling.on_final = finals.append
    for _ in range(3):                      # 96 ms 杂音
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    for _ in range(20):                     # 640 ms 静音
        rolling.poll(np.zeros(512, dtype=np.float32))
    assert finals == []


def test_window_overflow_forces_final():
    asr = ScriptedAsr(["很长的一句话"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=50, max_window_s=0.5,
                                                 min_decode_ms=50, min_silence_ms=10_000))
    finals: list[str] = []
    rolling.on_final = finals.append
    for _ in range(40):
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    assert rolling.forced_final >= 1
    assert finals
