"""第二路（系统声音）：投递、收尾、门限只作用于麦克风。"""
from __future__ import annotations

import queue

import numpy as np

from lcsay.engine import CaptionService, Engine, rolling_config
from lcsay.settings import Settings
from lcsay.stream_asr import RollingConfig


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


# ---------- 热键 = 开关（界面层：不碰真声卡，只看它下了什么命令） ----------
class _Events:
    def __init__(self):
        self.items: list[tuple[str, dict]] = []

    def put(self, item):
        self.items.append(item)

    def names(self):
        return [name for name, _payload in self.items]


class _StubEngine:
    def __init__(self, active: bool, ok: bool = True):
        self._active = active
        self._ok = ok
        self.calls: list[str] = []

    def speaker_active(self) -> bool:
        return self._active

    def begin_speaker(self):
        self.calls.append("begin")
        if not self._ok:
            return {"ok": False, "error": "设备打不开"}
        self._active = True
        return {"ok": True}

    def end_speaker(self):
        self.calls.append("end")
        self._active = False
        return {"ok": True}


def _stub(active: bool, ok: bool = True):
    from lcsay.app import LCSAYApp

    stub = type("Stub", (), {})()
    stub.engine = _StubEngine(active, ok)
    stub.events = _Events()
    stub._toggle_speaker = LCSAYApp._toggle_speaker.__get__(stub)
    return stub


def test_speaker_hotkey_starts_and_opens_the_window():
    """第一次按：先叫出固定窗口，再开始采集。"""
    stub = _stub(active=False)
    stub._toggle_speaker()
    assert stub.engine.calls == ["begin"]
    assert stub.events.names() == ["speaker_pin_open", "speaker_state"]
    assert stub.events.items[-1][1]["on"] is True


def test_speaker_hotkey_second_press_only_pauses():
    """再按一次只停识别：窗口不动（没有 pin_open 事件），状态写「关」。"""
    stub = _stub(active=True)
    stub._toggle_speaker()
    assert stub.engine.calls == ["end"]
    assert "speaker_pin_open" not in stub.events.names()
    assert stub.events.items[-1][1]["on"] is False


def test_speaker_hotkey_reports_failure_and_keeps_state_off():
    stub = _stub(active=False, ok=False)
    stub._toggle_speaker()
    assert stub.events.names() == ["speaker_pin_open", "error", "speaker_state"]
    assert stub.events.items[-1][1]["on"] is False


# ---------- 实时字幕：与麦克风同一份配置、同一条投递路 ----------
class FakeResult:
    text = ""


class FakeAsr:
    """只够滚动解码跑起来的假会话：拿不到锁就返回 None，和真的一样。"""

    def __init__(self):
        self.calls = 0

    def try_transcribe(self, pcm):
        self.calls += 1
        result = FakeResult()
        result.text = ""
        return result

    def transcribe(self, pcm):
        result = FakeResult()
        result.text = ""
        return result

    def close(self):
        pass


class FakeDevice:
    name = "假扬声器设备"


class FakeLoopStream:
    def __init__(self, *args, **kwargs):
        self.device = FakeDevice()
        self.backend = "wasapi-loopback"
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class FakeWatcher:
    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        pass

    def stop(self):
        pass


class FakeRolling:
    def __init__(self):
        self.fed: list[int] = []
        self.stopped = False
        self.cfg = RollingConfig()
        self.passes = 0
        self.skipped = 0
        self.forced_final = 0
        self.last_infer_ms = 0.0

    def feed(self, chunk):
        self.fed.append(len(chunk))

    def stop(self):
        self.stopped = True


def _patch_audio(monkeypatch):
    monkeypatch.setattr("lcsay.audio_loop.LoopbackStream", FakeLoopStream)
    monkeypatch.setattr("lcsay.audio_loop.DefaultDeviceWatcher", FakeWatcher)


def test_rolling_config_follows_shared_settings():
    settings = Settings()
    settings.asr_backend = "vulkan"
    settings.caption_step_ms = 0
    settings.caption_window_s = 7.5
    settings.caption_min_silence_ms = 650
    cfg = rolling_config(settings)
    assert cfg.step_ms == 400                 # vulkan 自动档
    assert cfg.max_window_s == 7.5
    assert cfg.min_silence_ms == 650
    settings.asr_backend = "cpu"
    assert rolling_config(settings).step_ms == 900
    settings.caption_step_ms = 250            # 手填就按手填的来
    assert rolling_config(settings).step_ms == 250


def test_speaker_and_mic_build_identical_caption_config(monkeypatch):
    """两条通道的滚动解码参数必须是同一份：同一句话在两个窗口里出字一样快。"""
    settings = Settings()
    settings.live_caption = True
    settings.caption_window_s = 9.0
    settings.caption_min_silence_ms = 500
    engine, _events, _ = make_engine(settings)
    engine.asr = FakeAsr()
    _patch_audio(monkeypatch)
    engine.begin_speaker()
    try:
        assert engine._speaker_rolling is not None
        expected = rolling_config(settings)
        assert engine._speaker_rolling.cfg == expected
        caption = CaptionService(engine)
        caption.begin(deliver=False)
        try:
            assert caption._rolling is not None
            assert caption._rolling.cfg == engine._speaker_rolling.cfg
        finally:
            caption.end()
    finally:
        engine.end_speaker()


def test_live_caption_off_falls_back_to_vad_segments(monkeypatch):
    settings = Settings()
    settings.live_caption = False
    engine, _events, _ = make_engine(settings)
    engine.asr = FakeAsr()
    _patch_audio(monkeypatch)
    engine.begin_speaker()
    try:
        assert engine._speaker_rolling is None
        assert engine._speaker_seg is not None      # 老路：VAD 切整段
    finally:
        engine.end_speaker()


def test_speaker_audio_feeds_rolling_not_queue():
    engine, _events, _ = make_engine()
    rolling = FakeRolling()
    engine._speaker_rolling = rolling
    engine._speaker_seg = FakeSegmenter([FakeSegment()])
    engine._asr_queue = FakeQueue()
    engine._on_speaker_audio(np.ones(1024, dtype=np.float32))
    assert rolling.fed == [1024]
    assert engine._asr_queue.submitted == []        # 实时字幕在跑就不重复投整段


def test_partial_emits_caption_event():
    engine, events, _ = make_engine()
    engine._on_speaker_partial("已经确定的半句", "还在猜")
    name, payload = events[-1]
    assert name == "speaker_caption"
    assert payload == {"stable": "已经确定的半句", "tentative": "还在猜",
                       "final": False}


def test_final_goes_into_translation_as_speaker_channel():
    engine, events, _ = make_engine()
    engine._speaker_rolling = FakeRolling()
    delivered: list[tuple[str, str]] = []
    engine.feed_sentence = lambda text, stt_ms=None, channel="mic": delivered.append(
        (text, channel))
    engine._on_speaker_final("  一句定稿的话  ")
    assert delivered == [("一句定稿的话", "speaker")]
    name, payload = events[-2]
    assert name == "speaker_caption" and payload["final"] is True
    assert events[-1][0] == "asr" and events[-1][1]["channel"] == "speaker"


def test_end_speaker_stops_rolling_and_clears_live_line():
    engine, events, _ = make_engine()
    stream = FakeStream()
    engine._speaker_stream = stream
    rolling = FakeRolling()
    engine._speaker_rolling = rolling
    result = engine.end_speaker()
    assert result["ok"] is True
    assert rolling.stopped is True
    assert engine._speaker_rolling is None
    assert any(name == "speaker_caption" and payload["final"]
               for name, payload in events)


# ---------- 窗口显示配置：设置 ⇄ 窗口 ----------
def _style_stub():
    from lcsay.app import LCSAYApp

    stub = type("Stub", (), {})()
    stub.settings = Settings()
    stub.calls: list[str] = []
    stub._schedule_save = lambda: stub.calls.append("save")
    stub._sync_pin_style_widgets = lambda: stub.calls.append("sync")
    stub._pin_style = LCSAYApp._pin_style.__get__(stub)
    stub._on_pin_style_change = LCSAYApp._on_pin_style_change.__get__(stub)
    return stub


def test_pin_style_comes_from_settings():
    stub = _style_stub()
    stub.settings.speaker_pin_font_size = 15
    stub.settings.speaker_pin_line_height = 26
    stub.settings.speaker_pin_theme = "light"
    stub.settings.speaker_pin_width = 640
    stub.settings.speaker_pin_height = 320
    style = stub._pin_style()
    assert style.font_size == 15
    assert style.line_height == 26
    assert style.theme == "light"
    assert (style.width, style.height) == (640, 320)


def test_window_style_change_is_persisted():
    from lcsay.pinbox import PinStyle

    stub = _style_stub()
    stub._on_pin_style_change(PinStyle(font_size=18, line_height=30, opacity=0.8,
                                       show_time=False, show_scrollbar=False,
                                       theme="dark", history_limit=50,
                                       width=700, height=360))
    s = stub.settings
    assert s.speaker_pin_font_size == 18
    assert s.speaker_pin_line_height == 30
    assert s.speaker_pin_opacity == 0.8
    assert s.speaker_pin_show_time is False
    assert s.speaker_pin_show_scrollbar is False
    assert s.speaker_pin_theme == "dark"
    assert s.speaker_pin_history_limit == 50
    assert (s.speaker_pin_width, s.speaker_pin_height) == (700, 360)
    assert stub.calls == ["sync", "save"]
