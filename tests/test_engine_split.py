"""`lcsay/engine/` 各模块的分支：屏幕文字、录音、扬声器、模型、本地服务、发布、气泡。"""

from __future__ import annotations

import sys
import time
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from lcsay.engine import (
    PHASE_ERROR,
    PHASE_FINALIZING,
    PHASE_IDLE,
    PHASE_LOADING,
    PHASE_READY,
    PHASE_RECORDING,
    Engine,
    EngineError,
)
from lcsay.engine import caption as caption_mod
from lcsay.engine import mic as mic_mod
from lcsay.engine import models as models_mod
from lcsay.engine import publish as publish_mod
from lcsay.settings import ENGINE_LOCAL, ENGINE_VOLC, Settings


class Result:
    def __init__(self, text="你好。"):
        self.text = text
        self.audio_seconds = 1.0
        self.infer_seconds = 0.1
        self.rtf = 0.1


class FakeAsr:
    supports_vocabulary = True
    load_seconds = 0.1
    hotwords: tuple = ()

    def __init__(self, text="你好。"):
        self.text = text

    def transcribe(self, _pcm):
        return Result(self.text)

    def try_transcribe(self, _pcm):
        return Result(self.text)

    def set_hotwords(self, terms):
        return len(terms)

    def warmup(self):
        return 0.0

    def close(self):
        raise RuntimeError("close failed")


class FakeTr:
    def __init__(self):
        self.closed = False

    def warmup(self):
        raise RuntimeError("offline")

    def preconnect(self):
        pass

    def translate_window(self, text):
        return (text, f"T:{text}")

    def translate_batch(self, sentences):
        return [(s, f"T:{s}") for s in sentences]

    def close(self):
        self.closed = True
        raise RuntimeError("x")


class Inline:
    def __init__(self, target, args=(), **_kw):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


class Sender:
    def __init__(self):
        self.log: list = []
        self.result = "sent"

    def __getattr__(self, name):
        def method(*args):
            self.log.append((name, *args))
            return self.result

        return method


def boom(*_a, **_k):
    raise RuntimeError("boom")


def loud(n=1024):
    return np.full(n, 0.3, np.float32)


@pytest.fixture
def eng(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    settings = Settings(history_enabled=False)
    events: list = []
    engine = Engine(lambda: settings, on_event=lambda n, d: events.append((n, d)))
    engine.cfg, engine.events = settings, events
    engine.fed = []
    monkeypatch.setattr(engine.stats, "save", lambda: None)
    monkeypatch.setattr(engine._history, "append", lambda *_a: None)
    yield engine
    engine._translators.clear()
    engine.asr = None
    engine.close()


def names(engine):
    return [n for n, _d in engine.events]


@pytest.fixture
def capture(eng, monkeypatch):
    monkeypatch.setattr(eng, "feed_sentence",
                        lambda s, *a, **k: eng.fed.append((s, k.get("channel", "mic"))))
    return eng


# ---------------------------------------------------------------- 屏幕文字
@pytest.fixture
def ocr(monkeypatch):
    state = SimpleNamespace(installed=True, charset=["a"], engine_error=False,
                            result=SimpleNamespace(text="a\nb", blocks=[]), recognize_error=False)

    class OcrEngine:
        def __init__(self, *_a, **_k):
            if state.engine_error:
                raise RuntimeError("onnx")

        def set_packs(self, _packs):
            pass

        def recognize(self, _frame):
            if state.recognize_error:
                raise RuntimeError("bad frame")
            return state.result

    class Watcher:
        def __init__(self, _engine, on_text, **_kw):
            self.on_text = on_text

        def start(self):
            pass

        def stop(self):
            raise RuntimeError("stop")

        def is_alive(self):
            return True

        def snapshot(self):
            return {"frames": 1}

    monkeypatch.setattr("lcsay.ocr_models.status",
                        lambda: {"installed": state.installed, "missing": ["det", "rec"]})
    monkeypatch.setattr("lcsay.ocr_models.det_path", lambda: "det")
    monkeypatch.setattr("lcsay.ocr_models.rec_path", lambda: "rec")
    monkeypatch.setattr("lcsay.ocr_models.extract_charset", lambda: state.charset)
    monkeypatch.setattr("lcsay.ocr_models.installed_packs", dict)
    monkeypatch.setattr("lcsay.ocr.OcrEngine", OcrEngine)
    monkeypatch.setattr("lcsay.ocr.OcrWatcher", Watcher)
    return state


@pytest.mark.parametrize("field, value", [
    ("installed", False), ("charset", []), ("engine_error", True)])
def test_ocr_load_problems(eng, ocr, field, value):
    setattr(ocr, field, value)
    assert not eng.load_ocr_models()["ok"]
    assert eng.ocr_status()["phase"] == "error"
    assert not eng.ocr_once(frame=np.zeros((2, 2)))["ok"]
    assert not eng.start_ocr()["ok"]


def test_ocr_once(eng, ocr, monkeypatch):
    assert eng.load_ocr_models()["ok"] and eng.load_ocr_models()["already"]
    block = SimpleNamespace(left=1, top=2, width=3, height=4)
    ocr.result = SimpleNamespace(text=" a ", blocks=[(block, "a"), (block, " ")])
    out = eng.ocr_once(frame=np.zeros((2, 2)))
    assert out["text"] == "a" and out["blocks"] == [{"text": "a", "x": 1, "y": 2, "w": 3, "h": 4}]
    block.quad = ((1, 2), (4, 3), (3, 6), (0, 5))
    assert eng.ocr_once(frame=np.zeros((2, 2)))["blocks"][0]["quad"] == [[1, 2], [4, 3], [3, 6],
                                                                       [0, 5]]
    monkeypatch.setattr("lcsay.screen.grab", lambda _r: None)
    assert "没有拿到" in eng.ocr_once(region=[0, 0, 1, 1])["error"]
    monkeypatch.setattr("lcsay.screen.grab", boom)
    assert "boom" in eng.ocr_once()["error"]
    ocr.recognize_error = True
    assert "bad frame" in eng.ocr_once(frame=np.zeros((2, 2)))["error"]


def test_ocr_start_stop(eng, ocr):
    assert eng.start_ocr()["ok"] and eng.start_ocr()["already"]
    assert eng.ocr_status()["running"] and eng.state()["ocr"]["running"]
    eng.unload_ocr_models()
    assert eng.ocr_status()["phase"] == "idle" and not eng.ocr_status()["loaded"]
    ocr.engine_error = True
    assert "onnx" in eng.start_ocr()["error"]


def test_ocr_status_survives_import_problems(eng, monkeypatch):
    monkeypatch.setattr("lcsay.ocr_models.status", boom)
    assert eng.ocr_status()["models"]["missing"] == ["boom"]


def test_ocr_text_translate_or_not(capture, monkeypatch):
    delivered: list = []
    monkeypatch.setattr(capture.router, "deliver", lambda *a: delivered.append(a))
    capture._on_ocr_text("  ", {})
    capture.cfg.ocr_translate = True
    capture._on_ocr_text("一\n二", {"ms": 3})
    assert capture.fed == [("一", "ocr"), ("二", "ocr")]
    capture.cfg.ocr_translate = False
    capture._on_ocr_text("三", None)
    assert delivered[0][:2] == ("ocr", "三")


# ---------------------------------------------------------------- 录音
def test_audio_callback_gate(eng):
    eng._on_audio(np.zeros(0, np.float32))
    eng.cfg.mic_gate_db = -10
    eng._on_audio(loud() * 0.01)
    assert not eng._parts[-1].any()
    eng.cfg.mic_gate_db = -100
    fed: list = []
    eng._caption.active = True
    eng._caption.feed = fed.append
    eng._on_audio(loud())
    assert fed and eng._parts[-1].any()
    eng._caption.active = False


def test_audio_is_not_buffered_once_captions_have_a_final(eng):
    """整段缓冲只给「一句都没定稿」兜底用；长时间开麦不能一直攒。"""
    eng._caption.active = True
    eng._caption.feed = lambda _chunk: None
    eng._on_audio(loud())
    assert eng._parts
    eng._caption.finals = ["第一句"]
    eng._on_audio(loud())
    eng._on_audio(loud())
    assert eng._parts == [] and eng._voiced_upto == 0
    eng._caption.active = False


def test_trim_feed(eng, monkeypatch):
    eng._trim_feed(0.0)                                      # 没开裁剪
    decisions = iter(["voiced", "trim", "trim", "other"])
    monkeypatch.setattr(mic_mod, "VOICED", "voiced")
    monkeypatch.setattr(mic_mod, "TRIM", "trim")
    eng._trim = SimpleNamespace(feed=lambda *_a: next(decisions), keep_blocks=1, speech_seen=True)
    eng._parts = [loud()] * 3
    eng._trim_feed(1.0)
    assert eng._voiced_upto == 3
    cut = iter([([loud()], 2), ([loud()], 0)])
    monkeypatch.setattr(mic_mod, "trim_buffer", lambda *_a: next(cut))
    eng._trim_feed(0.0)
    assert len(eng._parts) == 1 and eng._trimmed_s > 0
    eng._trim_feed(0.0)
    eng._trim_feed(0.0)
    assert eng.state()["speech_seen"] is True
    eng._trim = None


def test_mic_device_fallback(eng, monkeypatch):
    eng.cfg.mic_device_name = "Gone"
    monkeypatch.setattr(mic_mod, "list_devices", lambda: [])
    assert eng._mic_device(eng.cfg) == eng.cfg.device
    monkeypatch.setattr(mic_mod, "list_devices", lambda: [{"index": 1}])
    monkeypatch.setattr(mic_mod, "match_input_device", lambda *_a: (None, False))
    assert eng._mic_device(eng.cfg) is None and "info" in names(eng)


class Mic:
    fail = False

    def __init__(self, *_a, **_k):
        pass

    def start(self):
        if Mic.fail:
            raise OSError("busy")

    def stop(self):
        raise OSError("stop")


@pytest.fixture
def recording(capture, monkeypatch):
    Mic.fail = False
    monkeypatch.setattr(mic_mod, "MicStream", Mic)
    monkeypatch.setattr(mic_mod, "threading", SimpleNamespace(
        Thread=lambda **_k: SimpleNamespace(start=lambda: None)))
    monkeypatch.setattr(capture._incr, "begin", lambda: {"ok": True})
    capture.asr = FakeAsr()
    capture.cfg.live_caption = capture.cfg.partial_translate = False
    capture.cfg.translate_enabled = False
    capture.cfg.mic_device_name = ""
    return capture


def test_begin_end_cancel_toggle(recording):
    engine = recording
    engine.phase = PHASE_FINALIZING
    assert not engine.begin()["ok"] and not engine.toggle()["ok"]
    engine.phase = PHASE_LOADING
    assert not engine.toggle()["ok"]
    engine.phase = PHASE_IDLE
    assert engine.end() == {"ok": True, "was_active": False}
    engine.cfg.ptt_silence_trim_s = 5.0
    assert engine.toggle()["ok"] and engine._trim is not None
    assert engine.begin()["already"] and engine.takes == 1
    assert engine.state()["recording_s"] >= 0
    engine._incr.snapshot = lambda: {"sentences": 0}
    assert engine.toggle()["ok"] and engine.phase == PHASE_FINALIZING
    engine.phase = PHASE_IDLE
    engine.begin()
    assert engine.cancel()["ok"] and engine.phase == PHASE_READY


def test_begin_reports_mic_failure(recording):
    Mic.fail = True
    recording.cfg.live_caption = True
    with pytest.raises(EngineError, match="busy"):
        recording.begin()
    assert recording.phase == PHASE_ERROR and recording.mic_error
    assert recording._stream is None and not recording._caption.active      # 识别线程也收了
    recording.asr = SimpleNamespace(close=lambda: None)
    assert recording.unload_if_idle() and recording.asr is None     # 停在「出错」也照样闲置卸载


def test_recording_seconds_without_start(eng):
    eng.phase = PHASE_RECORDING
    assert eng.state()["recording_s"] == 0.0
    eng.phase = PHASE_IDLE


def test_finish_transcribes_and_reports_failures(capture, monkeypatch):
    capture.asr = FakeAsr("第一句。第二句。")
    monkeypatch.setattr(capture, "_ensure_vad", boom)
    monkeypatch.setattr(capture._incr, "end", lambda **_k: None)
    monkeypatch.setattr(capture._incr, "snapshot", lambda: {})
    monkeypatch.setattr(capture.stats, "record_pages", boom)
    capture._parts = [loud(4000)]
    capture._finish([])
    assert capture.fed and capture.phase == PHASE_READY
    capture._parts = [loud(10)]
    assert capture._transcribe_parts() == []
    capture._parts = [loud(4000)]
    capture.asr = FakeAsr("")
    assert capture._transcribe_parts() == [] and capture._transcribe_parts() == []
    monkeypatch.setattr(capture._incr, "end", boom)
    capture._finish(["x"])
    assert "error" in names(capture)
    monkeypatch.undo()                                       # 收尾时引擎还要正常关


# ---------------------------------------------------------------- 音频 → 文字 → 翻译队列
def test_feed_from_audio(capture, monkeypatch):
    capture._feed_from_audio(loud())                        # 没有模型
    capture.asr = FakeAsr()
    monkeypatch.setattr(capture, "_ensure_vad", boom)
    capture._feed_from_audio(loud(100))
    capture._feed_from_audio(loud(4000))
    assert capture.fed
    capture.asr = FakeAsr("")
    capture._feed_from_audio(loud(4000))


def test_asr_queue_results(capture):
    job = SimpleNamespace(pcm=None)
    capture._on_asr_result("speaker", job, Result("一。"))
    capture._on_asr_result("speaker", job, Result(""))
    assert capture.fed == [("一。", "speaker")] and "speaker_source" in names(capture)
    assert capture._record("ocr", "x", None) == {}


def test_drain_and_redecode(eng, monkeypatch):
    eng._drain_asr_queue()
    snaps = iter([{"pending": 1, "busy": True}, {"pending": 0, "busy": False}])
    eng._asr_queue = SimpleNamespace(snapshot=lambda: next(snaps), stop=lambda: None, running=True)
    eng._drain_asr_queue()
    eng._asr_queue = None
    assert eng._redecode(loud()) == ""
    eng.asr = FakeAsr("补")
    assert eng._redecode(loud()) == "补"
    eng.asr = SimpleNamespace(transcribe=boom)
    assert eng._redecode(loud()) == ""
    monkeypatch.setattr("lcsay.engine.sentences.REDECODE_TRIES", 2)
    monkeypatch.setattr("lcsay.engine.sentences.REDECODE_WAIT_S", 0.0)
    eng.asr = SimpleNamespace(try_transcribe=lambda _p: None)
    assert eng._redecode(loud()) == ""
    eng.asr = None


def test_feed_sentence_variants(eng, monkeypatch):
    seen: list = []
    monkeypatch.setattr(eng, "_typing", lambda _a: None)
    monkeypatch.setattr(eng._incr, "feed", lambda s, m: seen.append((s, m)))
    eng.feed_sentence("  ")
    eng.feed_sentence("好", 12.4)
    assert seen == [("好", {"stt_ms": 12})]
    monkeypatch.setattr(eng._incr, "feed", boom)
    eng.feed_sentence("好")
    monkeypatch.setattr(eng._incr, "begin", boom)
    eng._ensure_channel_queue()


# ---------------------------------------------------------------- 扬声器
class Loop:
    fail = False

    def __init__(self, _dev, on_audio, *_a, **_k):
        if Loop.fail:
            raise OSError("no loopback")
        self.device = SimpleNamespace(name="Headphones")
        self.backend = "wasapi"

    def start(self):
        pass

    def stop(self):
        raise OSError


class Rolling:
    def __init__(self):
        self.cfg = SimpleNamespace(step_ms=1, max_window_s=1.0, min_silence_ms=1.0)
        self.passes = self.skipped = self.idle_skips = self.forced_final = self.valley_cuts = 0
        self.infer_total = 0.0
        self.final_audio, self.last_infer_ms = loud(), 3.0
        self.fail = False
        self.on_error = None

    def start(self):
        pass

    def stop(self):
        if self.fail:
            raise RuntimeError

    def feed(self, _c):
        if self.fail:
            raise RuntimeError


@pytest.fixture
def speaker(capture, monkeypatch):
    Loop.fail = False
    rolling = Rolling()
    monkeypatch.setattr("lcsay.engine.speaker.new_stream", lambda *_a, **_k: rolling)
    monkeypatch.setattr("lcsay.audio_loop.LoopbackStream", Loop)
    watcher = SimpleNamespace(start=lambda: None, stop=boom)
    monkeypatch.setattr("lcsay.audio_loop.DefaultDeviceWatcher", lambda cb: watcher)
    monkeypatch.setattr(capture, "_ensure_speaker_vad",
                        lambda: SimpleNamespace(reset=lambda: None))
    monkeypatch.setattr(capture, "_ensure_asr_queue",
                        lambda: SimpleNamespace(submit=lambda *a: capture.fed.append(a)))
    capture.asr = FakeAsr()
    capture.cfg.live_caption = True
    capture.cfg.speaker_process = ""
    capture.rolling = rolling
    return capture


def test_speaker_live_caption(speaker):
    engine = speaker
    assert engine.begin_speaker()["ok"] and engine.begin_speaker()["already"]
    engine.rolling.on_partial("稳", "猜")
    engine.rolling.on_final("定。")
    engine.rolling.on_final("")
    engine.rolling.on_error("lost")
    assert ("定。", "speaker") in engine.fed and "error" in names(engine)
    engine._on_speaker_audio(loud())
    engine.rolling.fail = True
    engine._on_speaker_audio(loud())
    assert engine.toggle_speaker()["ok"] and not engine.speaker_active()
    engine._speaker_show = False
    engine._on_speaker_partial("a", "b")


def test_speaker_vad_load_failure_and_stream_failure(speaker, monkeypatch):
    monkeypatch.setattr(speaker, "_ensure_speaker_vad", boom)
    Loop.fail = True
    stopped: list = []
    speaker.rolling.stop = lambda: stopped.append(1)
    assert not speaker.begin_speaker()["ok"]
    assert stopped and speaker._speaker_rolling is None         # 识别线程不能留着
    assert speaker.state()["speaker"]["phase"] == "error"
    speaker.phase = PHASE_READY
    speaker.asr = SimpleNamespace(close=lambda: None)
    assert speaker.unload_if_idle() and speaker.asr is None     # 闲置卸载照常


def test_speaker_loads_model_when_needed(speaker, monkeypatch):
    speaker.asr = None
    monkeypatch.setattr(speaker, "load", lambda: setattr(speaker, "asr", FakeAsr()))
    assert speaker.toggle_speaker()["ok"]
    speaker.unload()
    assert not speaker.speaker_active()


def test_speaker_segmenter_path(speaker, monkeypatch):
    segments = [SimpleNamespace(duration=0.1, audio=loud()),
                SimpleNamespace(duration=1.0, audio=loud())]
    seg = SimpleNamespace(feed=lambda _c: segments, flush=lambda: segments)
    monkeypatch.setattr("lcsay.vad.StreamSegmenter", lambda *_a: seg)
    speaker.cfg.live_caption = speaker.cfg.speaker_partial_translate = False
    assert speaker.begin_speaker()["ok"] and speaker._speaker_seg is seg
    speaker._on_speaker_audio(loud())
    speaker._on_speaker_audio(None)
    assert len(speaker.fed) == 1
    seg.feed = boom
    speaker._on_speaker_audio(loud())
    seg.feed = lambda _c: segments
    monkeypatch.setattr(speaker, "_ensure_asr_queue", boom)
    speaker._on_speaker_audio(loud())
    speaker.end_speaker()


def test_device_change_restarts(speaker, monkeypatch):
    monkeypatch.setattr("lcsay.engine.speaker.threading", SimpleNamespace(Thread=Inline))
    speaker._on_default_device_changed("a", "b")            # 没在听
    speaker.begin_speaker()
    speaker._on_default_device_changed("a", "b")
    assert speaker.events[-1] == ("speaker_device", {"ok": True, "device": "Headphones"})
    monkeypatch.setattr(speaker, "begin_speaker", boom)
    speaker._speaker_stream = Loop("", None)
    speaker._on_default_device_changed("a", "b")
    assert speaker.events[-1][1]["ok"] is False


# ---------------------------------------------------------------- 模型与翻译器
def test_translator_cache(eng, monkeypatch):
    built: list = []
    monkeypatch.setattr(models_mod, "build_translator",
                        lambda _s: built.append(FakeTr()) or built[-1])
    first = eng.get_translator()
    assert eng.get_translator() is first and eng.get_translator(purpose="partial") is not first
    for i in range(9):
        eng.cfg.model = f"m{i}"
        eng.get_translator()
    assert built[0].closed and len(eng._translators) <= 8


@pytest.mark.parametrize("backend", ["cpu", "sensevoice", "edge"])
def test_load_backends(eng, monkeypatch, tmp_path, backend):
    eng.cfg.asr_backend = backend
    monkeypatch.setattr(models_mod, "asr_model_path", lambda *_a: tmp_path / "m")
    monkeypatch.setattr(models_mod.gpulib, "effective_backend", lambda b: (b, "note"))
    monkeypatch.setattr(models_mod, "build_asr", lambda *_a, **_k: FakeAsr())
    monkeypatch.setattr("lcsay.sensevoice.SenseVoiceASR", lambda *_a, **_k: FakeAsr())
    monkeypatch.setattr("lcsay.edge_asr.EdgeASR", lambda **_k: FakeAsr())
    monkeypatch.setattr(eng, "get_translator", lambda *_a, **_k: FakeTr())
    out = eng.load()
    assert out["ok"] and out["backend"] == backend and eng.load()["cached"]
    eng.cfg.hotword_enabled = True
    assert eng.apply_hotwords(["a"])["count"] == 1
    assert eng.unload_if_idle() and not eng.unload_if_idle()
    assert not eng.apply_hotwords()["loaded"]


def test_load_failures(eng, monkeypatch, tmp_path):
    monkeypatch.setattr(models_mod, "asr_model_path", lambda *_a: None)
    with pytest.raises(EngineError, match="下载"):
        eng.load()
    monkeypatch.setattr(models_mod, "asr_model_path", lambda *_a: tmp_path / "m")
    monkeypatch.setattr(models_mod.gpulib, "effective_backend", lambda b: ("cpu", ""))
    broken = FakeAsr()
    broken.warmup = boom
    broken.close = lambda: None
    monkeypatch.setattr(models_mod, "build_asr", lambda *_a, **_k: broken)
    with pytest.raises(EngineError, match="boom"):
        eng.load()
    assert eng.asr_error


@pytest.mark.parametrize("usable", ["vulkan", "cpu"])
def test_benchmark(eng, monkeypatch, usable):
    monkeypatch.setattr("lcsay.models.qwen3_path", lambda *_a: None)
    with pytest.raises(EngineError):
        eng.benchmark()
    monkeypatch.setattr("lcsay.models.qwen3_path", lambda *_a: "model")
    monkeypatch.setattr(models_mod.gpulib, "effective_backend", lambda _b: (usable, ""))

    def run(_path, backends, progress):
        progress("cpu", 1.0)
        return backends

    monkeypatch.setattr(models_mod.asr_bench, "run", run)
    assert eng.benchmark()[-1] == "cpu" and "asr_bench_step" in names(eng)


def test_load_registers_vulkan_in_process_without_restart(eng, monkeypatch, tmp_path):
    """显卡库刚补下、原生运行时早先已经 import 过：加载时就地注册 vulkan，不用重启。"""
    eng.cfg.asr_backend = "vulkan"
    monkeypatch.setattr(models_mod, "asr_model_path", lambda *_a: tmp_path / "m")
    monkeypatch.setattr(models_mod, "build_asr", lambda *_a, **_k: FakeAsr())
    monkeypatch.setattr(eng, "get_translator", lambda *_a, **_k: FakeTr())
    calls: list = []
    usable = {"value": "cpu"}

    def activate():
        calls.append(1)
        usable["value"] = "vulkan"
        return True

    monkeypatch.setattr(models_mod.gpulib, "restart_required", lambda: not calls)
    monkeypatch.setattr(models_mod.gpulib, "activate", activate)
    monkeypatch.setattr(models_mod.gpulib, "effective_backend",
                        lambda _b: (usable["value"],
                                    "" if usable["value"] == "vulkan" else "restart"))
    out = eng.load()
    assert calls == [1] and out["backend"] == "vulkan" and not out["backend_note"]


def test_benchmark_registers_vulkan_in_process_without_restart(eng, monkeypatch):
    monkeypatch.setattr("lcsay.models.qwen3_path", lambda *_a: "model")
    monkeypatch.setattr(models_mod.gpulib, "restart_required", lambda: True)
    calls: list = []
    monkeypatch.setattr(models_mod.gpulib, "activate", lambda: calls.append(1) or True)
    monkeypatch.setattr(models_mod.gpulib, "effective_backend", lambda _b: ("vulkan", ""))
    seen: list = []

    def run(_path, backends, progress):
        seen.append(backends)
        return backends

    monkeypatch.setattr(models_mod.asr_bench, "run", run)
    assert eng.benchmark() == ("vulkan", "cpu")
    assert calls == [1] and seen == [("vulkan", "cpu")]


# ---------------------------------------------------------------- 本地翻译服务
class Local:
    probe = False
    start_result: dict

    def __init__(self, *_a, **_k):
        self.running = True

    def _probe(self):
        return Local.probe

    def start(self):
        return Local.start_result

    def warmup(self):
        return 0.1

    def stop(self):
        return {"ok": True, "was_running": True}

    def status(self):
        return {"running": True}

    def base_url(self):
        return "http://local"


@pytest.fixture
def local(eng, monkeypatch):
    state = SimpleNamespace(installed=True, exe="exe", engine=eng)
    Local.probe, Local.start_result = False, {"ok": True}
    monkeypatch.setattr("lcsay.local_engine.LocalEngine", Local)
    monkeypatch.setattr("lcsay.local_models.model_status",
                        lambda _q: {"installed": state.installed})
    monkeypatch.setattr("lcsay.local_models.runtime_status", lambda: {})
    monkeypatch.setattr("lcsay.local_models.runtime_exe", lambda: state.exe)
    monkeypatch.setattr("lcsay.local_models.model_path", lambda _q: "gguf")
    monkeypatch.setattr("lcsay.engine.local_mt.threading", SimpleNamespace(Thread=Inline))
    eng.cfg.engine = ENGINE_LOCAL
    return state


def test_local_model_lifecycle(local):
    engine = local.engine
    assert engine.local_status()["service"] == {"running": False}
    assert engine.load_local_model()["base_url"] == "http://local"
    assert engine.load_local_model()["already"]
    assert engine.local_status()["service"]["running"]
    engine.ensure_local_model()
    assert engine.unload_local_model()["was_running"]
    assert not engine.unload_local_model()["was_running"]


def test_local_model_missing_parts(local, monkeypatch):
    engine = local.engine
    local.installed = False
    assert "下载" in engine.load_local_model()["error"]
    local.installed, local.exe = True, None
    assert "运行时" in engine.load_local_model()["error"]
    local.exe = "exe"
    Local.start_result = {"ok": False, "error": "port"}
    assert engine.load_local_model()["error"] == "port"
    monkeypatch.setitem(sys.modules, "lcsay.local_models", None)
    assert not engine.load_local_model()["ok"] and "error" in engine.local_status()


def test_local_load_cancelled_midway(local, monkeypatch):
    engine = local.engine

    def start(_self):
        engine.unload_local_model()
        return {"ok": True}

    monkeypatch.setattr(Local, "start", start)
    assert engine.load_local_model()["error"] == "已取消"


@pytest.mark.parametrize("case", ["probe", "ready", "failed", "raises"])
def test_auto_load(local, monkeypatch, case):
    engine = local.engine
    Local.probe = case == "probe"
    if case == "failed":
        local.installed = False
    if case == "raises":
        monkeypatch.setattr(engine, "load_local_model", boom)
    engine.ensure_local_model()
    states = [d["state"] for n, d in engine.events if n == "local_model"]
    assert engine._local_ready.is_set()
    assert states == {"probe": [], "ready": ["loading", "ready"]}.get(case, ["loading", "failed"])


# ---------------------------------------------------------------- 发布、统计、粘贴
def test_annotation_failures(eng, monkeypatch):
    monkeypatch.setattr(publish_mod.romanize, "for_channel", lambda *_a: boom)
    monkeypatch.setattr(publish_mod.romanize, "for_window_mine", boom)
    monkeypatch.setattr(publish_mod.romanize, "for_spoken", boom)
    assert eng._roman("中") == "" and eng._window_roman("a", "b") == {}
    assert eng._source_roman("a", "mic") == ""


def test_statistics_never_break_publishing(eng, monkeypatch):
    saved: list = []
    monkeypatch.setattr(eng.stats, "save", lambda: saved.append(1))
    for _ in range(10):
        eng.record_channel_display("ocr", "x")
        eng._record_stats_publish("d", "s", eng.cfg, {})
    assert len(saved) == 2
    monkeypatch.setattr(eng.stats, "record_publish", boom)
    monkeypatch.setattr(eng.stats, "record_channel_sentence", boom)
    eng.record_channel_display("ocr", "x")
    eng._record_stats_publish("d", "s", eng.cfg, {})


def test_session_paste(eng, monkeypatch):
    pasted: list = []
    monkeypatch.setattr(publish_mod, "paste_text", lambda t, **_k: pasted.append(t) or True)
    eng.cfg.clipboard_auto_paste, eng.cfg.clipboard_paste_when = False, "session"
    eng._paste_session()
    eng._paste_when_drained()
    eng.cfg.clipboard_auto_paste = True
    eng._paste_session()                                    # 还没有内容
    eng._session_pairs = [("hello", "你好")]
    for mode in ("source", "both", "translation"):
        eng.cfg.clipboard_mode = mode
        assert eng.clipboard_payload()
    monkeypatch.setattr(publish_mod, "threading", SimpleNamespace(Thread=Inline))
    waits = iter([False, True])
    eng._incr.wait_drained = lambda _t: next(waits)
    eng._paste_when_drained()
    assert pasted and "paste" in names(eng)

    def next_take(timeout):
        if timeout:
            eng._take += 1
        return False

    eng._incr.wait_drained = next_take
    eng._paste_when_drained()
    assert eng._paste_pending


def test_translate_failures(eng, monkeypatch):
    eng._mic_fail_at = float("-inf")
    eng._on_translate_failed("原", {}, "mic")
    eng._on_translate_failed("原", {}, "mic")
    assert names(eng).count("error") == 1
    eng._on_translate_failed(" ", {}, "speaker")
    monkeypatch.setattr(eng.router, "deliver", boom)
    eng._on_translate_failed("原", {"line": 1}, "speaker")
    eng._on_untranslated("原", {"chatbox": [1]})
    assert names(eng).count("untranslated") == 2


# ---------------------------------------------------------------- 气泡
@pytest.fixture
def chat(eng, monkeypatch):
    sender = Sender()
    monkeypatch.setattr(eng, "_sender", lambda _s: sender)
    eng.sender = sender
    eng.cfg.osc_enabled = True
    return eng


def test_window_channel_meta(chat, monkeypatch):
    got: list = []
    monkeypatch.setattr(chat.router, "deliver", lambda *a: got.append(a))
    monkeypatch.setattr(chat, "_roman", lambda *_a: "r")
    monkeypatch.setattr(chat, "_source_roman", lambda *_a: "sr")
    chat.cfg.annotate_inline = True
    assert chat._send_chatbox("t", 0, "speaker", src="s", token=1, line=2) is None
    assert got[0][2] == {"channel": "speaker", "src": "s", "token": 1, "line": 2, "roman": "r",
                         "src_roman": "sr", "roman_inline": True}
    monkeypatch.setattr(chat.router, "has", lambda _c: True)
    assert chat._send_chatbox("t", 0, "mic", src="s")["args"][0] == "sent"
    assert got[-1][2] == {"channel": "mic", "src": "s"}
    chat.sender.result = ""
    assert chat._send_chatbox("t", 0) is None
    chat.cfg.osc_enabled = False
    assert chat._send_chatbox("t", 0) is None


def test_partial_offers(chat, monkeypatch):
    offered: list = []
    monkeypatch.setattr(chat._partial, "offer", lambda *a: offered.append(a))
    monkeypatch.setattr(chat, "get_translator", lambda *_a, **_k: FakeTr())
    chat.cfg.engine, chat.cfg.partial_translate = ENGINE_VOLC, True
    chat.cfg.translate_enabled = True
    chat.offer_partial("mic", "a", "b")
    assert offered
    chat.cfg.engine = ENGINE_LOCAL
    chat._local_ready.clear()
    chat.offer_partial("mic", "a", "b")
    chat._local_ready.set()
    assert len(offered) == 1
    chat.cfg.engine = "index"
    assert chat._translate_partial("mic", "好") == "T:好"


def test_live_asr_preview(chat, monkeypatch):
    monkeypatch.setattr(chat._incr, "unsent", lambda: 0)
    chat.cfg.partial_translate = True
    chat.cfg.live_chatbox = False
    chat.show_live_asr("半句")
    assert chat.events[-1] == ("chatbox_live", {"text": ""})   # 没译文、又关了实时上屏
    chat.cfg.live_chatbox = True
    chat.show_live_asr("半句")
    assert chat.events[-1] == ("chatbox_live", {"text": "(半句)"})  # 开着就先放原文
    chat._partial_dst = "half"
    chat.cfg.rules_enabled = True
    chat._screen = ("上一条", time.monotonic())
    chat.cfg.min_interval_s = 0.0
    chat.show_live_asr("半句")
    assert "half" in chat.events[-1][1]["text"]
    chat._edit = SimpleNamespace(active=True, finish=lambda _t: None, update=lambda _t: None)
    before = len(chat.events)
    chat.show_live_asr("半句")
    assert len(chat.events) == before
    chat.update_bubble_edit("x")
    chat.clear_chatbox()
    assert ("clear",) in chat.sender.log
    chat._edit = None


@pytest.mark.parametrize("content", ["改过的", "  "])
def test_bubble_edit(chat, monkeypatch, content):
    class Edit:
        def __init__(self, text, send, done):
            self.text, self.send, self.done, self.active = text, send, done, True

        def finish(self, text):
            if text is not None:
                self.send(text)
                self.done(text, False)
            self.active = False

        def join(self, _t):
            pass

        def update(self, text):
            self.send(text)

    monkeypatch.setattr("lcsay.engine.chatbox.BubbleEdit", Edit)
    released: list = []
    monkeypatch.setattr(chat._incr, "release", lambda: released.append(1))
    chat.begin_bubble_edit("原文")
    chat.update_bubble_edit(content)
    chat.begin_bubble_edit("第二次")
    chat.end_bubble_edit(content)
    assert released and "bubble_edit_done" in names(chat)
    chat.cfg.osc_enabled = False
    chat._edit.send("x")


def test_typing_indicator(chat):
    chat.cfg.typing_indicator = True
    chat.set_typing(True)
    chat.set_typing(True)
    assert chat.sender.log.count(("typing", True)) == 1
    chat._typing_at -= 5
    chat.set_typing(True)                                   # 还在打：过一会儿再报一次
    assert chat.sender.log.count(("typing", True)) == 2
    chat._typing(False)                                     # 说的那句翻完了，打字框里还没打完
    assert chat._typing_lit and ("typing", False) not in chat.sender.log
    chat.sender.typing = boom
    chat.set_typing(False)
    chat._typing_lit = False


# ---------------------------------------------------------------- 字幕服务与离线用法
def test_caption_service(eng, monkeypatch):
    service = eng._caption
    assert not service.begin()["ok"]
    rolling = Rolling()
    stopped: list = []
    rolling.stop = lambda: stopped.append(1)
    monkeypatch.setattr(caption_mod, "new_stream", lambda *_a, **_k: rolling)
    eng.asr = FakeAsr()
    assert service.begin()["ok"] and service.begin(show=True)["ok"] and stopped
    rolling.on_error("lost")
    rolling.on_partial("稳", "猜")
    assert "caption" in names(eng) and "error" in names(eng)
    service.feed(np.zeros(0, np.float32))
    service.feed(loud())
    service.end()


def test_offline_helpers(eng, monkeypatch, tmp_path):
    monkeypatch.setattr(eng, "get_translator", lambda *_a, **_k: FakeTr())
    assert eng.translate_text("  ") == []
    assert eng._variant("en").target_lang == "en" and eng._variant(None) is eng.cfg
    path = tmp_path / "a.wav"

    def write(width, channels, rate):
        with wave.open(str(path), "wb") as out:
            out.setnchannels(channels)
            out.setsampwidth(width)
            out.setframerate(rate)
            out.writeframes(b"\x00" * width * channels * rate)

    write(1, 1, 16000)
    with pytest.raises(EngineError):
        eng.translate_wav(str(path))
    write(2, 2, 8000)
    monkeypatch.setattr(eng, "load", lambda: setattr(eng, "asr", FakeAsr()))
    monkeypatch.setattr(eng, "_ensure_vad", boom)
    out = eng.translate_wav(str(path), "en")
    assert out["pairs"][0]["dst"].startswith("T:")
    assert eng.preview_messages([("你好", "hello")])


def test_emit_and_close_swallow_errors(eng, monkeypatch):
    eng._on_event = boom
    eng.emit("x")
    eng._on_event = None
    eng.emit("x")
    eng._ocr_watcher = SimpleNamespace(stop=boom)
    eng._speaker_stream = SimpleNamespace(stop=boom)
    eng._translators[("k",)] = FakeTr()
    monkeypatch.setattr(eng.stats, "save", boom)
    monkeypatch.setattr(eng, "unload_local_model", boom)
    eng.close()
    assert eng._translators == {}
