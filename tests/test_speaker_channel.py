"""第二路（系统声音）：投递、收尾、门限只作用于麦克风。"""
from __future__ import annotations

import queue

import numpy as np

from lcsay.engine import Engine
from lcsay.settings import Settings


def make_engine(settings: Settings | None = None):
    settings = settings or Settings()
    events: list[tuple[str, dict]] = []
    engine = Engine(lambda: settings, on_event=lambda n, p: events.append((n, p)))
    return engine, events, settings


class FakeQueue:
    running = True

    def __init__(self):
        self.submitted: list[tuple[str, int]] = []

    def submit(self, channel, pcm, meta=None):
        self.submitted.append((channel, len(pcm)))
        return True

    def snapshot(self):
        return {"pending": 0, "busy": False}


class FakeSegment:
    def __init__(self, duration=1.0, size=16000):
        self.duration = duration
        self.audio = np.full(size, 0.05, dtype=np.float32)


class FakeSegmenter:
    def __init__(self, segments=None):
        self._segments = segments or []

    def feed(self, chunk):
        return list(self._segments)

    def flush(self):
        segments, self._segments = self._segments, []
        return segments


class FakeStream:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


def test_speaker_audio_is_submitted_with_channel_tag():
    engine, _events, _ = make_engine()
    fake_queue = FakeQueue()
    engine._asr_queue = fake_queue
    engine._speaker_seg = FakeSegmenter([FakeSegment()])
    engine._on_speaker_audio(np.ones(1024, dtype=np.float32))
    assert fake_queue.submitted == [("speaker", 16000)]
    assert engine._speaker_phase == "idle"          # 回调不改状态


def test_short_segment_is_ignored():
    engine, _events, _ = make_engine()
    fake_queue = FakeQueue()
    engine._asr_queue = fake_queue
    engine._speaker_seg = FakeSegmenter([FakeSegment(duration=0.1)])
    engine._on_speaker_audio(np.ones(1024, dtype=np.float32))
    assert fake_queue.submitted == []


def test_end_speaker_flushes_tail_and_stops_stream():
    engine, _events, _ = make_engine()
    fake_queue = FakeQueue()
    engine._asr_queue = fake_queue
    stream = FakeStream()
    engine._speaker_stream = stream
    engine._speaker_seg = FakeSegmenter([FakeSegment()])
    result = engine.end_speaker()
    assert stream.stopped is True
    assert result["ok"] is True
    assert fake_queue.submitted == [("speaker", 16000)]
    assert engine.speaker_active() is False


def test_state_exposes_speaker_block():
    engine, _events, settings = make_engine()
    settings.speaker_enabled = True
    state = engine.state()
    assert "speaker" in state
    assert state["speaker"]["enabled"] is True
    assert state["speaker"]["phase"] == "idle"
    assert state["speaker"]["hotkey"] == "shift+alt+r"


def test_mic_gate_drops_quiet_segment():
    settings = Settings()
    settings.mic_gate_enabled = True
    engine, events, _ = make_engine(settings)
    engine._asr_q = queue.Queue()
    quiet = np.zeros(16000, dtype=np.float32)
    assert engine._gate_segment(quiet) is False
    assert engine._asr_q.empty()
    assert any(name == "gate" for name, _payload in events)


def test_mic_gate_passes_loud_segment():
    settings = Settings()
    settings.mic_gate_enabled = True
    engine, _events, _ = make_engine(settings)
    engine._asr_q = queue.Queue()
    loud = np.full(16000, 0.2, dtype=np.float32)
    assert engine._gate_segment(loud) is True
    assert engine._asr_q.qsize() == 1


def test_gate_off_by_default_passes_everything():
    engine, _events, _ = make_engine()
    engine._asr_q = queue.Queue()
    assert engine._gate_segment(np.zeros(16000, dtype=np.float32)) is True
    assert engine._asr_q.qsize() == 1
