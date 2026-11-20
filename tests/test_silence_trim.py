"""空段丢弃 + typing 提前点亮：不开麦、不联网。

空段丢弃的判定本身在 lcsay/silence_trim.py 里，这里验的是引擎这一侧的接线：
- ptt 模式：录音开着一直不说话 → _parts 被裁、录音不结束、vad 模式不受影响
- typing：ASR 出一句就点亮，收尾/取消时熄灭
"""

from __future__ import annotations

import numpy as np
import pytest

from lcsay.engine import Engine
from lcsay.settings import Settings
from lcsay.silence_trim import TRIM, VOICED, SilenceTrimmer, trim_buffer

BLOCK_S = 0.064
SILENT = 0.0005
LOUD = 0.03


def _engine(**overrides) -> Engine:
    settings = Settings()
    for key, value in overrides.items():
        setattr(settings, key, value)
    return Engine(lambda: settings)


class _FakeSender:
    def __init__(self) -> None:
        self.calls: list[bool] = []

    def typing(self, active: bool = True) -> None:
        self.calls.append(bool(active))


# ---------------- 判定层 ----------------

def test_trimmer_stops_after_five_seconds_of_silence():
    tr = SilenceTrimmer(5.0, started_at=0.0)
    t = 0.0
    last = None
    for _ in range(int(4.7 / BLOCK_S)):
        t += BLOCK_S
        last = tr.feed(SILENT, t) or last
    assert last is None
    assert tr.speech_seen is False
    for _ in range(8):
        t += BLOCK_S
        last = tr.feed(SILENT, t) or last
    assert last == TRIM
    # 裁过一次之后重新计时，不会每块都裁
    t += BLOCK_S
    assert tr.feed(SILENT, t) is None


def test_trimmer_needs_three_blocks_to_count_as_speech():
    tr = SilenceTrimmer(5.0, started_at=0.0)
    assert tr.feed(0.5, 0.1) is None          # 单块爆音
    assert tr.speech_seen is False
    assert tr.feed(LOUD, 0.2) is None
    assert tr.feed(LOUD, 0.3) == VOICED      # 第 3 块才算「说上话」
    assert tr.feed(LOUD, 0.4) == VOICED
    assert tr.speech_seen is True


def test_trim_buffer_keeps_spoken_head_and_tail():
    chunks = [f"c{i}" for i in range(100)]
    kept, dropped = trim_buffer(chunks, voiced_upto=0, keep_blocks=6)
    assert dropped == 94 and len(kept) == 6 and kept == chunks[-6:]

    kept, dropped = trim_buffer(chunks, voiced_upto=40, keep_blocks=6)
    assert kept[:40] == chunks[:40]           # 说过的一个不丢
    assert dropped == 54 and len(kept) == 46

    kept, dropped = trim_buffer(chunks[:10], voiced_upto=8, keep_blocks=6)
    assert dropped == 0 and kept is chunks[:10] or kept == chunks[:10]


# ---------------- 引擎层：空段丢弃 ----------------

def test_engine_trims_idle_recording_without_stopping():
    engine = _engine(ptt_silence_trim_s=5.0, ptt_speech_rms=0.008, mode="ptt")
    engine._trim = SilenceTrimmer(5.0, started_at=0.0)
    engine._block_s = BLOCK_S
    engine._parts = []
    engine._voiced_upto = 0
    engine.phase = "recording"

    t = 0.0
    for _ in range(int(12 / BLOCK_S)):
        t += BLOCK_S
        engine._parts.append(np.zeros(1024, dtype=np.float32))
        engine._trim_feed(SILENT, now=t)

    assert engine.phase == "recording"               # 录音没被结束
    assert len(engine._parts) < 90                   # 缓冲远小于录进来的量
    assert engine._trimmed_s > 9.0
    assert engine.state()["speech_seen"] is False


def test_engine_keeps_spoken_part_when_trimming():
    engine = _engine(ptt_silence_trim_s=5.0, mode="ptt")
    engine._trim = SilenceTrimmer(5.0, started_at=0.0)
    engine._block_s = BLOCK_S
    engine._parts = []
    engine._voiced_upto = 0

    t = 0.0
    for _ in range(20):
        t += BLOCK_S
        engine._parts.append(np.ones(1024, dtype=np.float32))
        engine._trim_feed(LOUD, now=t)
    spoken = len(engine._parts)
    assert spoken == 20
    assert engine._trim.speech_seen is True

    for _ in range(int(8 / BLOCK_S)):
        t += BLOCK_S
        engine._parts.append(np.zeros(1024, dtype=np.float32))
        engine._trim_feed(SILENT, now=t)

    assert len(engine._parts) >= spoken
    assert engine._trimmed_s > 0


def test_vad_mode_has_no_trimmer():
    engine = _engine(mode="vad")
    # begin() 才会建 trimmer；vad 模式即使配置了也不建
    settings = Settings()
    settings.mode = "vad"
    settings.ptt_silence_trim_s = 5.0
    e2 = Engine(lambda: settings)
    assert e2._trim is None


# ---------------- 引擎层：typing ----------------

def test_typing_lights_on_first_sentence_and_goes_off():
    engine = _engine(typing_indicator=True, osc_enabled=True)
    sender = _FakeSender()
    engine._sender = lambda s: sender       # 换成假的，不打 OSC

    engine.feed_sentence("今天天气不错")
    assert sender.calls == [True]
    assert engine._typing_lit is True

    engine.feed_sentence("第二句")
    assert sender.calls == [True]           # 幂等，不重复点亮

    engine._typing(False)
    assert sender.calls == [True, False]
    assert engine._typing_lit is False


def test_typing_respects_switches():
    engine = _engine(typing_indicator=False, osc_enabled=True)
    sender = _FakeSender()
    engine._sender = lambda s: sender
    engine.feed_sentence("一句")
    assert sender.calls == []

    engine2 = _engine(typing_indicator=True, osc_enabled=False)
    sender2 = _FakeSender()
    engine2._sender = lambda s: sender2
    engine2.feed_sentence("一句")
    assert sender2.calls == []


def test_typing_survives_sender_failure():
    engine = _engine(typing_indicator=True, osc_enabled=True)

    def boom(s):
        raise RuntimeError("OSC 端口被占")

    engine._sender = boom
    engine.feed_sentence("一句")             # 不应抛
    assert engine._typing_lit is False
