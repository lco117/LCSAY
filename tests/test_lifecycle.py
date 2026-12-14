"""两条通道的生命周期与采集：停止/定稿不丢句、静音补块、拔麦克风、换播放设备、退出顺序。"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np

from lcsay.audio import match_input_device
from lcsay.audio_loop import SilenceFiller, default_output_id
from lcsay.engine import PHASE_FINALIZING, PHASE_RECORDING, Engine
from lcsay.settings import Settings
from lcsay.stream_asr import RollingConfig, RollingStreamASR

VOICE = np.full(512, 0.05, dtype=np.float32)


class BusyAsr:
    """实时那条路永远抢不到锁（另一条通道正在识别），阻塞版本能拿到结果。"""

    def try_transcribe(self, _pcm):
        return None

    def transcribe(self, _pcm):
        return SimpleNamespace(text="整句结果")

    def close(self):
        pass


def _wait(condition, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return bool(condition())


def _settings(**kw) -> Settings:
    settings = Settings(**kw)
    settings.osc_enabled = False
    settings.live_caption = False
    return settings


# ---------------------------------------------------------------- 滚动识别
def test_stop_drains_queued_audio_and_decodes_even_when_session_is_busy():
    rolling = RollingStreamASR(BusyAsr(), RollingConfig(step_ms=60_000, min_silence_ms=60_000))
    finals: list[str] = []
    rolling.on_final = finals.append
    rolling.start()
    for _ in range(20):
        rolling.feed(VOICE)
    rolling.stop()
    assert finals == ["整句结果"]


def test_silence_commit_waits_for_the_session():
    rolling = RollingStreamASR(BusyAsr(), RollingConfig(live=False, step_ms=100,
                                                        min_silence_ms=300))
    finals: list[str] = []
    rolling.on_final = finals.append
    for _ in range(12):
        rolling.poll(VOICE)
    rolling.poll(np.zeros(512 * 12, dtype=np.float32))
    assert finals == ["整句结果"]


# ---------------------------------------------------------------- 回环静默时不回调
def test_silence_filler_paces_zero_blocks_and_gives_up():
    blocks: list[np.ndarray] = []
    filler = SilenceFiller(blocks.append, block=1024, rate=16000, idle_s=0.25, max_s=3.0)
    filler.tick(100.0)
    assert not blocks                                    # 从没收到过声音：不用补
    filler.mark(100.0)
    filler.tick(100.2)
    assert not blocks                                    # 正常回调间隔内
    now = 100.25
    while now < 110.0:
        filler.tick(now)
        now += 0.02
    seconds = len(blocks) * 1024 / 16000
    assert 2.9 <= seconds <= 3.1 and not blocks[0].any()
    filler.mark(111.0)
    filler.tick(111.5)
    assert len(blocks) * 1024 / 16000 > seconds          # 下一段声音之后照样补


def test_default_output_id_is_safe_to_call():
    assert isinstance(default_output_id(), str)


# ---------------------------------------------------------------- 麦克风按名称找
def test_match_input_device_prefers_saved_name_over_index():
    devices = [{"index": 3, "name": "Webcam", "hostapi": "MME"},
               {"index": 5, "name": "USB Mic", "hostapi": "MME"},
               {"index": 9, "name": "USB Mic", "hostapi": "Windows WASAPI"}]
    assert match_input_device(devices, 3, "USB Mic", "Windows WASAPI") == (9, True)
    assert match_input_device(devices, 3, "USB Mic", "MME") == (5, True)
    assert match_input_device(devices, 5, "USB Mic", "MME") == (5, True)
    assert match_input_device(devices, 3, "Gone", "MME") == (None, False)
    assert match_input_device(devices, 3, "", "MME") == (3, True)


# ---------------------------------------------------------------- 引擎
class DeadMic:
    """打开成功、之后一块数据都不给：拔掉了的麦克风。"""

    def __init__(self, *_a, **_kw):
        self.stopped = False

    def start(self):
        pass

    def stop(self):
        self.stopped = True


def test_unplugged_mic_stops_recording_with_a_message(monkeypatch):
    monkeypatch.setattr("lcsay.engine.mic.MicStream", DeadMic)
    monkeypatch.setattr("lcsay.engine.mic.MIC_STALL_S", 0.3)
    events: list[tuple[str, dict]] = []
    settings = _settings()
    engine = Engine(lambda: settings, on_event=lambda n, p: events.append((n, p)))
    engine.asr = BusyAsr()
    engine._incr = MagicMock(active=False)               # 不要真的连翻译端点
    engine._incr.snapshot.return_value = {}
    monkeypatch.setattr(engine.stats, "save", lambda: None)
    engine.begin()
    try:
        assert _wait(lambda: engine.phase != PHASE_RECORDING)
        # 错误事件在 end() 返回之后才发，机器忙的时候比 phase 变化晚一点
        assert _wait(lambda: any(name == "error" for name, _ in events))
    finally:
        engine.cancel()


def test_begin_is_refused_while_previous_take_is_finishing(monkeypatch):
    monkeypatch.setattr("lcsay.engine.mic.MicStream", DeadMic)
    engine = Engine(lambda: _settings())
    engine.asr = BusyAsr()
    engine.phase = PHASE_FINALIZING
    assert engine.begin()["ok"] is False
    assert engine._stream is None


def test_close_stops_everything_before_releasing_the_model(monkeypatch):
    order: list[str] = []
    engine = Engine(lambda: _settings())
    monkeypatch.setattr(engine.stats, "save", lambda: None)
    engine.asr = SimpleNamespace(close=lambda: order.append("asr"))
    engine._speaker_stream = SimpleNamespace(stop=lambda: order.append("speaker"))
    engine._ocr_watcher = SimpleNamespace(stop=lambda: order.append("ocr"))
    engine._local_engine = SimpleNamespace(stop=lambda: order.append("llama") or {"ok": True})
    engine.close()
    assert order[-1] == "asr" and set(order) == {"speaker", "ocr", "llama", "asr"}


def test_speaker_channel_has_its_own_vad_state(monkeypatch):
    monkeypatch.setattr("lcsay.vad.SileroVadModel", lambda *_a: object())
    engine = Engine(lambda: _settings())
    assert engine._ensure_vad() is engine._ensure_vad()
    assert engine._ensure_speaker_vad() is not engine._ensure_vad()


def test_default_output_change_restarts_the_speaker_channel(monkeypatch):
    events: list[tuple[str, dict]] = []
    engine = Engine(lambda: _settings(), on_event=lambda n, p: events.append((n, p)))
    calls: list[str] = []
    engine._speaker_stream = object()
    monkeypatch.setattr(engine, "end_speaker", lambda: calls.append("end") or {"ok": True})
    monkeypatch.setattr(engine, "begin_speaker",
                        lambda: calls.append("begin") or {"ok": True, "device": "耳机"})
    engine._on_default_device_changed("a", "b")
    assert _wait(lambda: events and events[-1][0] == "speaker_device")
    assert calls == ["end", "begin"] and events[-1][1]["ok"] is True
    engine._speaker_stream = None


# ---------------------------------------------------------------- 界面开关
def test_switching_speaker_off_is_saved_even_when_not_running(qtbot, tmp_path, monkeypatch):
    from lcsay.ui.context import AppContext
    from lcsay.ui.controllers import SpeakerController

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ctx = AppContext(Settings(speaker_enabled=True))
    ctx.engine = SimpleNamespace(speaker_active=lambda: False)
    speaker = SpeakerController(ctx, parent=ctx)
    speaker.set_enabled(False)
    for thread in threading.enumerate():       # 别让工作线程活过 ctx（Qt 对象会被它回收）
        if thread.name == "speaker-channel":
            thread.join(timeout=5)
    assert ctx.settings.speaker_enabled is False
    ctx.save_now()
    assert Settings.load().speaker_enabled is False
