"""引擎层：不开麦、不联网，只验证编排与状态机。"""

from __future__ import annotations

import pytest
from conftest import FakeTranslator

from lcsay.engine import PHASE_IDLE, Engine, EngineError
from lcsay.settings import Settings


def _engine(settings: Settings) -> tuple[Engine, list[tuple[str, dict]]]:
    events: list[tuple[str, dict]] = []
    return Engine(lambda: settings, on_event=lambda n, p: events.append((n, p))), events


def test_translate_text_uses_translator(monkeypatch):
    settings = Settings()
    engine, _events = _engine(settings)
    fake = FakeTranslator()
    monkeypatch.setattr(engine, "get_translator", lambda s=None: fake)
    pairs = engine.translate_text("你好。今天不错。")
    assert len(pairs) == 2
    assert pairs[0]["dst"].startswith("JA:")
    assert fake.calls


def test_state_shape():
    engine, _ = _engine(Settings())
    state = engine.state()
    for key in ("phase", "level", "spectrum", "caption", "asr", "translator", "incr", "recent"):
        assert key in state
    assert state["phase"] == PHASE_IDLE


def test_feed_sentence_before_begin_is_safe():
    engine, _ = _engine(Settings())
    engine.feed_sentence("你好")          # 没 begin 就不该崩
    assert engine.state()["incr"]["published"] == 0


def test_end_without_begin():
    engine, _ = _engine(Settings())
    assert engine.end()["was_active"] is False


def test_begin_without_model_raises(monkeypatch):
    monkeypatch.setattr("lcsay.models.qwen3_path", lambda: None)
    settings = Settings()
    settings.mic_device = -1
    engine, _ = _engine(settings)
    with pytest.raises(EngineError):
        engine.begin()
    assert engine.phase in (PHASE_IDLE, "error")


def test_publish_records_recent_and_history(monkeypatch, tmp_path):
    settings = Settings()
    settings.osc_enabled = False
    engine, events = _engine(settings)
    from lcsay.outputs import HistoryLog

    engine._history = HistoryLog(path=tmp_path / "h.jsonl")
    engine._on_published("こんにちは", "你好")
    assert engine.recent[-1]["dst"] == "こんにちは"
    assert any(name == "published" for name, _ in events)
    assert (tmp_path / "h.jsonl").is_file()


def _recording_engine(monkeypatch, settings):
    """造一个只差音频的引擎：asr 假、麦克风假，收尾走真实 _finish。"""
    engine, events = _engine(settings)

    class FakeAsr:
        def transcribe(self, pcm):
            class R:
                text = "兜底整段识别。"
                language = "zh"
                audio_seconds = 1.0
                infer_seconds = 0.1
                rtf = 0.1

            return R()

    engine.asr = FakeAsr()
    engine.asr_info = {"backend": "cpu"}

    fed: list[str] = []
    ended = {"n": 0}

    class FakeIncr:
        active = True

        def begin(self):
            return {"ok": True}

        def feed(self, sentence, meta=None):
            fed.append(sentence)

        def end(self, wait_s=2.0):
            ended["n"] += 1
            return {"ok": True, "snapshot": {}}

        def snapshot(self):
            return {"sentences": len(fed), "published": len(fed)}

    engine._incr = FakeIncr()
    return engine, events, fed, ended


def test_finish_does_not_repost_caption_finals(monkeypatch):
    """字幕定稿时已 feed 过；收尾不能再投一遍（否则 chatbox 与日志都两条）。"""
    settings = Settings()
    settings.mode = "ptt"
    engine, _events, fed, ended = _recording_engine(monkeypatch, settings)
    engine._finish(["第一句。", "第二句。"])
    assert fed == []                 # 没有二次投递
    assert ended["n"] == 1           # 但队列收尾照常


def test_finish_falls_back_when_no_caption_finals(monkeypatch):
    """字幕一句都没定稿（说得很短/字幕关着）→ 整段兜底识别投递一次。"""
    settings = Settings()
    settings.mode = "ptt"
    engine, _events, fed, _ended = _recording_engine(monkeypatch, settings)
    import numpy as np

    engine._parts = [np.full(16000, 0.05, dtype=np.float32)]
    engine._finish([])
    assert fed == ["兜底整段识别。"]   # 只投一次，不是两次


def test_finish_in_vad_mode_does_not_repost(monkeypatch):
    settings = Settings()
    settings.mode = "vad"
    engine, _events, fed, ended = _recording_engine(monkeypatch, settings)
    import queue

    engine._asr_q = queue.Queue()
    engine._finish([])
    assert fed == []
    assert ended["n"] == 1


def test_button_label_follows_mode():
    from lcsay import i18n
    from lcsay.ui_common import button_label, status_text

    i18n.set_language("zh")          # 默认界面语言是英文，这组断言针对中文文案
    assert button_label("ptt", False) == "开始说话"
    assert button_label("ptt", True) == "结束"
    assert button_label("vad", False) == "开始监听"
    assert button_label("vad", True) == "停止监听"
    assert status_text("vad", 3.2).startswith("监听中")
    assert status_text("ptt", 3.2).startswith("录音中")
    i18n.set_language("en")


def test_auto_load_setting_defaults_off():
    """默认不自动加载：vulkan 一加载就吃约 800 MiB 显存，别让「打开看一眼」付这钱。"""
    from lcsay.settings import Settings

    assert Settings().auto_load_model is False
    # 1.1.0 之后写下的配置里带 config_version，用户显式打开就照办
    on = Settings.from_dict({"auto_load_model": True, "config_version": 1})
    assert on.auto_load_model is True
    off = Settings.from_dict({"auto_load_model": False, "config_version": 1})
    assert off.auto_load_model is False


def test_legacy_config_follows_new_default():
    """老配置（没有 config_version）里的 auto_load_model=True 是当时的默认值，
    升级时跟一次新默认，否则「启动不自动加载」这个改动对老用户等于没发生。"""
    from lcsay.settings import Settings

    legacy = Settings.from_dict({"auto_load_model": True, "hotkey": "ctrl+alt+k"})
    assert legacy.auto_load_model is False
    assert legacy.hotkey == "ctrl+alt+k"        # 其它设置一个都不能动
    assert legacy.config_version == 4      # 一路补到当前版本


def test_clipboard_payload_modes():
    settings = Settings()
    engine, _ = _engine(settings)
    engine._session_pairs = [("こんにちは", "你好"), ("元気？", "你好吗")]
    for mode, expected in (
        ("translation", "こんにちは\n元気？"),
        ("source", "你好\n你好吗"),
        ("both", "こんにちは (你好)\n元気？ (你好吗)"),
    ):
        settings.clipboard_mode = mode
        assert engine.clipboard_payload() == expected
    settings.clipboard_mode = "translation"
    assert engine.clipboard_payload([]) == ""


def test_published_records_timings(monkeypatch, tmp_path):
    settings = Settings()
    settings.osc_enabled = False
    engine, events = _engine(settings)
    from lcsay.outputs import HistoryLog

    engine._history = HistoryLog(path=tmp_path / "h.jsonl")
    engine._on_published("こんにちは", "你好", {"stt_ms": 420, "translate_ms": 610})
    item = engine.recent[-1]
    assert item["stt_ms"] == 420
    assert item["translate_ms"] == 610
    assert any(name == "published" for name, _ in events)


class FakeVad:
    def reset(self):
        return None

    def probability(self, block):
        return 0.0


def test_caption_delivers_only_when_asked():
    """vad 模式下字幕只显示不投递；ptt 模式才投递（否则一句会被翻两次）。"""
    settings = Settings()
    settings.osc_enabled = False
    engine, events = _engine(settings)
    fed: list[tuple[str, object]] = []
    engine.feed_sentence = lambda sentence, stt_ms=None, **_: fed.append((sentence, stt_ms))

    caption = engine._caption
    caption.deliver = False
    with caption._lock:
        caption.finals = []
    caption._on_final("只在字幕里出现")
    assert fed == []
    assert any(name == "caption" and payload.get("final")
               for name, payload in events)

    caption.deliver = True
    caption._on_final("这句要翻译")
    assert [s for s, _ in fed] == ["这句要翻译"]


def test_begin_starts_caption_in_vad_mode(monkeypatch):
    settings = Settings()
    settings.mode = "vad"
    settings.live_caption = True
    settings.auto_load_model = False
    engine, _events = _engine(settings)
    engine.asr = object()                       # 不让 load() 真的去建会话

    monkeypatch.setattr(engine, "_ensure_vad", lambda: FakeVad())
    import lcsay.engine as engine_mod

    class DummyStream:
        def __init__(self, *a, **kw):
            self.started = False

        def start(self):
            self.started = True

        def stop(self):
            return None

    monkeypatch.setattr(engine_mod, "MicStream", DummyStream)
    monkeypatch.setattr(engine._incr, "begin", lambda: {"ok": True})

    engine.begin()
    assert engine._caption.deliver is False     # vad：字幕只显示
    engine.cancel()


def test_begin_starts_caption_delivering_in_ptt_mode(monkeypatch):
    settings = Settings()
    settings.mode = "ptt"
    settings.live_caption = True
    engine, _events = _engine(settings)
    engine.asr = object()
    import lcsay.engine as engine_mod

    class DummyStream:
        def __init__(self, *a, **kw):
            pass

        def start(self):
            pass

        def stop(self):
            pass

    monkeypatch.setattr(engine_mod, "MicStream", DummyStream)
    monkeypatch.setattr(engine._incr, "begin", lambda: {"ok": True})
    engine.begin()
    assert engine._caption.deliver is True
    engine.cancel()


def test_caption_begin_reads_configured_silence():
    """CaptionService.begin() 必须把 caption_min_silence_ms 传给 RollingConfig。"""
    settings = Settings()
    settings.caption_min_silence_ms = 800
    engine, _ = _engine(settings)
    engine.asr = object()                      # 不建真会话；没有音频喂进来就不会解码
    assert engine._caption.begin(deliver=True)["ok"] is True
    rolling = engine._caption._rolling
    try:
        assert rolling.cfg.min_silence_ms == 800.0
    finally:
        engine._caption.end()


def test_send_chatbox_returns_wire_payload(monkeypatch):
    """发给 chatbox 的记录必须是"实际发出去的那一包"，不是调用者想发的内容。"""
    settings = Settings()
    settings.osc_enabled = True
    settings.play_sound = False
    engine, _ = _engine(settings)

    seen = {}

    class FakeSender:
        def wait_turn(self, gap):
            seen["gap"] = gap

        def send(self, text):
            seen["text"] = text
            return text[:144]                      # 模拟被截到 144 字

    monkeypatch.setattr(engine, "_sender", lambda s: FakeSender())
    long_text = "长" * 200
    payload = engine._send_chatbox(long_text, 0.0)
    assert payload["address"] == "/chatbox/input"
    assert payload["args"] == [long_text[:144], True, False]
    assert payload["ts"] > 0


def test_published_item_has_time_and_chatbox(monkeypatch, tmp_path):
    settings = Settings()
    engine, _ = _engine(settings)
    payload = {"ts": 1.0, "address": "/chatbox/input", "args": ["x", True, False]}
    engine._on_published("译文", "原文", {"stt_ms": 12, "translate_ms": 34,
                                         "chatbox": [payload]})
    item = engine.recent[-1]
    assert item["src"] == "原文" and item["dst"] == "译文"
    assert item["ts"] > 0
    assert item["chatbox"] == [payload]
    # 没有报文时不塞假的：空列表
    engine._on_published("译文2", "原文2", {"stt_ms": 1, "translate_ms": 2})
    assert engine.recent[-1]["chatbox"] == []


def test_finish_flushes_vad_tail(monkeypatch):
    """vad 收尾要把还没到静音时长的最后半句也识别掉。"""
    import queue

    settings = Settings()
    settings.mode = "vad"
    engine, _events = _engine(settings)

    class Segment:
        duration = 1.2
        audio = "PCM"

    class FakeSegmenter:
        def __init__(self):
            self.flushed = False

        def flush(self):
            self.flushed = True
            return [Segment()]

    segmenter = FakeSegmenter()
    engine._segmenter = segmenter
    engine._asr_q = queue.Queue()
    engine._asr_thread = None
    engine.asr = None

    engine._finish([])
    assert segmenter.flushed is True
    items = []
    while not engine._asr_q.empty():
        items.append(engine._asr_q.get())
    assert "PCM" in items            # 尾部段被投进识别队列
    assert items[-1] is None         # 然后才收工


def test_non_mic_sentence_starts_translation_queue(monkeypatch):
    """图像识别/扬声器不经过 begin()，但它们的句子也得有人翻。

    以前这两路的 feed 在 incr 没 active 时被直接丢掉：既不翻译，
    也不进统计（发布回调才记账）。
    """
    settings = Settings()
    engine, _ = _engine(settings)
    monkeypatch.setattr(engine, "get_translator", lambda s=None: FakeTranslator())
    assert engine.state()["incr"].get("active") is False
    engine.feed_sentence("你好", channel="ocr")
    assert engine.state()["incr"].get("active") is True
    engine._incr.end(wait_s=0.5)


def test_mic_sentence_alone_does_not_start_queue():
    """麦克风那条仍然由 begin() 决定：没开始录音就不该起翻译线程。"""
    engine, _ = _engine(Settings())
    engine.feed_sentence("你好")
    assert engine.state()["incr"].get("active") is False


def test_extra_output_sink_on_mic_channel_gets_text_even_when_osc_is_off():
    """router 上登记的额外输出端（OutputSink）：不依赖 OSC 开关；没人登记时不多做任何事。"""
    from lcsay.router import OutputSink

    settings = Settings()
    settings.osc_enabled = False
    engine, _ = _engine(settings)
    assert engine._send_chatbox("没人登记", 0.0, src="x") is None     # 默认路径照旧

    got = []

    def my_sink(text, meta):
        got.append((text, meta))

    assert isinstance(my_sink, OutputSink)
    engine.router.register("mic", my_sink)
    assert engine._send_chatbox("你好", 0.0, src="原文") is None      # OSC 关着仍返回 None
    assert got == [("你好", {"channel": "mic", "src": "原文"})]

    def boom(text, meta):
        raise RuntimeError("sink down")

    engine.router.register("mic", boom)
    engine._send_chatbox("再来一句", 0.0)                             # 坏出口不拖垮发送
    assert got[-1][0] == "再来一句"
