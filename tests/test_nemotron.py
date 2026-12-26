"""用有独占限制的假 session 检查调用序列。不打开麦克风、显卡或模型权重。"""
from __future__ import annotations

import sys
from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pytest

from lcsay import gpulib, models
from lcsay.engine._common import new_stream
from lcsay.nemotron import NemotronASR, NemotronStream, locale
from lcsay.nemotron_hotwords import TextHotwords
from lcsay.settings import Settings
from lcsay.stream_asr import RollingConfig, RollingStreamASR
from lcsay.voice_split import Voice


class Stream:
    def __init__(self, session, language):
        self.session = session
        self.language = language
        self.frames = []
        self.finals = 0

    def __enter__(self):
        assert not self.session.busy
        self.session.busy = True
        return self

    def __exit__(self, *exc):
        self.session.busy = False

    def feed(self, pcm):
        if self.session.fail:
            self.session.fail = False
            raise RuntimeError("feed failed")
        assert not self.finals
        self.frames.append(pcm.copy())
        return SimpleNamespace(result_changed=True)

    def text(self):
        return SimpleNamespace(committed="你好", tentative="世", display="你好世")

    def finalize(self):
        self.finals += 1
        assert self.finals == 1

    def snapshot(self):
        assert self.finals
        return SimpleNamespace(text="你好世界", language=self.language)


class Model:
    capabilities = SimpleNamespace(supports_streaming=True, languages=("zh-CN", "en-US", "ja-JP"))

    def __init__(self, path, backend, device):
        self.device = device or SimpleNamespace(name="CPU", description="CPU")
        self.streams = []
        self.busy = self.closed = self.fail = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        assert not self.busy
        self.closed = True

    def session(self):
        return nullcontext(self)

    def stream(self, *, language, family, timestamps):
        assert not self.closed
        stream = Stream(self, language)
        stream.right = family.att_context_right
        stream.timestamps = timestamps
        self.streams.append(stream)
        return stream

    def run(self, *args, **kwargs):
        pytest.fail("本地原生流不应做离线窗口解码")


@pytest.fixture
def devices(monkeypatch):
    created = []

    def model(*args, **kwargs):
        created.append(Model(*args, **kwargs))
        return created[-1]

    def gpu(kind, name):
        return SimpleNamespace(kind="vulkan", device_type=kind, name=name, description=kind)

    lib = SimpleNamespace(Model=model, ParakeetStreamOptions=SimpleNamespace,
                          backends=lambda: [gpu("igpu", "Vulkan0"), gpu("gpu", "Vulkan1")])
    monkeypatch.setitem(sys.modules, "transcribe_cpp", lib)
    monkeypatch.setattr(gpulib, "prepare", lambda: None)
    return created


@pytest.fixture
def asr(devices):
    owner = NemotronASR("fake.gguf", language_of=lambda c: "zh" if c == "mic" else "auto")
    yield owner
    owner.close()
    assert all(m.closed for m in devices)


def frame(value=0.1):
    return np.full(1600, value, np.float32)


def test_no_replay_and_one_final_on_stop(asr, devices):
    stream = new_stream(asr, RollingConfig(live=True, step_ms=3000))
    assert isinstance(stream, NemotronStream)
    partials, finals = [], []
    stream.on_partial = lambda a, b: partials.append((a, b))
    stream.on_final = finals.append
    stream.start()
    frames = [frame(i / 10) for i in range(1, 10)]
    for chunk in frames:
        stream.feed(chunk)
    stream.stop()
    stream.stop()
    native, = devices[0].streams
    assert partials == [("你好", "世")] and finals == ["你好世界"]
    assert native.finals == stream.stream_finals == 1
    np.testing.assert_array_equal(np.concatenate(native.frames), np.concatenate(frames))
    np.testing.assert_array_equal(stream.final_audio, np.concatenate(frames))
    assert stream.stream_samples == stream.total_in == stream.fed
    assert not stream.worker_errors and not stream.dropped_samples


def test_no_speech_or_short_noise_does_not_decode(asr, devices):
    stream = asr.stream(RollingConfig(live=False))
    for value in (0, 0, 0, 0.1, 0, 0, 0, 0):
        stream.poll(frame(value))
    stream.stop()
    assert not devices[0].streams


def test_pause_turn_end_and_new_language(asr, devices):
    stream = asr.stream(RollingConfig(live=False, min_silence_ms=200, hold_ms=500))
    stream.turn_end = lambda audio: 0
    finals = []
    stream.on_final = finals.append
    for value in (1, 1, 1, 0, 0):
        stream.poll(frame(value))
    assert stream.holds == 1 and not finals
    for _ in range(3):
        stream.poll(frame(0))
    assert finals == ["你好世界"]
    asr.language_of = lambda channel: "ja"
    for _ in range(4):
        stream.poll(frame())
    stream.stop()
    assert len(finals) == 2
    assert [s.language for s in devices[0].streams] == ["zh-CN", "ja-JP"]


def test_two_channels_prepared_before_first_frame(asr, devices):
    mic = new_stream(asr, RollingConfig(), channel="mic")
    speaker = new_stream(asr, RollingConfig(), channel="speaker")
    mic.start()
    speaker.start()
    assert len(devices) == 2
    assert not devices[0].streams
    assert devices[1].streams[0].finals == 1  # 仅预热
    for _ in range(5):
        mic.feed(frame(0.1))
        speaker.feed(frame(0.2))
    mic.stop()
    speaker.stop()
    assert not mic.worker_errors and not speaker.worker_errors
    assert devices[0].streams[-1].language == "zh-CN"
    assert devices[1].streams[-1].language is None
    np.testing.assert_allclose(mic.final_audio, 0.1)
    np.testing.assert_allclose(speaker.final_audio, 0.2)
    assert len(devices) == 2


def test_cancel_and_unload_release_in_order(asr, devices):
    stream = asr.stream(RollingConfig(live=False))
    for _ in range(4):
        stream.poll(frame())
    asr.close()
    assert not devices[0].closed
    stream.cancel()
    assert devices[0].closed and not devices[0].streams[0].finals
    with pytest.raises(RuntimeError, match="已卸载"):
        asr.stream(RollingConfig()).start()


def test_error_resets_only_failed_utterance(asr, devices):
    errors = []
    devices[0].fail = True
    stream = asr.stream(RollingConfig())
    stream.on_error = errors.append
    stream.start()
    for _ in range(7):
        stream.feed(frame())
    stream.stop()
    assert len(errors) == stream.worker_errors == 1
    assert [s.finals for s in devices[0].streams] == [0, 1]
    assert not devices[0].busy


def test_window_limit_and_vad_do_not_replay(asr, devices):
    vad = SimpleNamespace(probability=lambda pcm: 1)
    stream = asr.stream(RollingConfig(live=False, max_window_s=0.5), vad=vad)
    for i in range(10):
        stream.poll(frame(i / 1000))   # 能量不足，取 VAD 判断
    stream.stop()
    assert stream.forced_final == stream.stream_finals == 2
    assert stream.stream_samples == 16000
    assert [s.finals for s in devices[0].streams] == [1, 1]


def test_local_selection_and_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    settings = Settings.load()
    assert settings.asr_model == "0.6b"
    for key, name, size in (("nemotron", "nemotron-3.5-asr-streaming", 751_094_240),
                            ("nemotron-en", "nemotron-speech-streaming-en", 729_650_176)):
        settings.asr_model = key
        settings.save()
        assert Settings.load().asr_model == key
        spec = models.qwen3_model(key)
        assert spec.file == f"{name}-0.6b-Q8_0.gguf"
        assert spec.size == size and len(spec.sha256) == 64
        mirrors = models.mirrors_for(key)
        assert mirrors and all(spec.file in item["url"] for item in mirrors)
    assert type(new_stream(object(), RollingConfig())) is RollingStreamASR
    assert locale("zh-Hant", ("zh-CN",)) == "zh-CN"
    assert locale("auto", ("zh-CN",)) is None
    assert locale("unsupported", ("zh-CN",)) is None


@pytest.mark.parametrize("key,right", [("nemotron-en", 1), ("nemotron", 3)])
def test_model_language_and_context_in_both_channels(devices, tmp_path, monkeypatch, key, right):
    from unittest.mock import Mock

    from lcsay.engine import Engine

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr("lcsay.engine.models.asr_model_path", lambda *_: tmp_path / "model.gguf")
    cfg = Settings(asr_model=key, asr_backend="cpu", source_lang="zh", speaker_source_lang="ja",
                   ocr_source_lang="fr", history_enabled=False, osc_enabled=False,
                   hotword_enabled=True, hotwords="VRChat\n小绫", translate_enabled=False)
    engine = Engine(lambda: cfg)
    engine.get_translator = Mock(return_value=SimpleNamespace(warmup=lambda: 0))
    simulate(monkeypatch, transcript("open V R Chat"))
    try:
        info = engine.load(warmup=False)
        assert info["native_streaming"] and info["hotword_support"]
        english = key == "nemotron-en"
        assert info["model_name"] == ("Nemotron 3" if english else "Nemotron 3.5")
        for channel, code, hint in (("mic", "zh", "zh-CN"), ("speaker", "ja", "ja-JP")):
            assert engine._source_lang_of(channel) == ("en" if english else code)
            stream = new_stream(engine.asr, RollingConfig(live=False), channel=channel)
            finals = []
            stream.on_final = finals.append
            for _ in range(5):
                stream.poll(frame())
            stream.stop()
            assert finals == ["open VRChat"]
            native = devices[0].streams[-1]
            assert native.right == right
            assert native.language == (None if english else hint)
            assert native.timestamps == ("token" if channel == "speaker" else "none")
        assert engine.asr.chinese("mic") is not english
        assert engine.settings().ocr_source_lang == "fr"
        assert (cfg.source_lang, cfg.speaker_source_lang) == ("zh", "ja")
        if english:
            assert engine._incr._settings().source_lang == "en"
            assert engine._incr._settings().speaker_source_lang == "en"
            assert engine.asr.transcribe(frame()).language == "en"
            cfg.asr_backend = "edge"
            assert engine._source_lang_of("mic") == "zh"
    finally:
        engine.close()


@pytest.mark.parametrize("kind", ["igpu", "gpu"])
def test_device_selection_by_type_not_index(devices, kind):
    owner = NemotronASR("model.gguf", backend="vulkan", device_type=kind)
    assert owner.device_name == kind
    owner.close()


def transcript(text, *pieces):
    tokens = [SimpleNamespace(text=s, t0_ms=t, t1_ms=t + 80) for t, s in pieces]
    return SimpleNamespace(text=text, tokens=tokens, language="zh-CN")


def simulate(monkeypatch, result, committed=None):
    monkeypatch.setattr(Stream, "snapshot", lambda s: result)
    monkeypatch.setattr(Stream, "text", lambda s: SimpleNamespace(
        committed=result.text if committed is None else committed, tentative=""))


def test_late_speaker_turn_preserves_time_audio_and_context(asr, devices, monkeypatch):
    # 先说的英文热词合并后长度改变。对齐必须在原文上做。
    result = transcript("V R Chat。今天去哪", (80, "V"), (160, "R"), (320, "▁Chat"),
                        (560, "。"), (640, "今天"), (960, "去哪"))
    simulate(monkeypatch, result)
    asr.set_hotwords(["VRChat"])
    stream = asr.stream(RollingConfig(live=False), channel="speaker")
    finals, previews = [], []
    stream.on_final = lambda s: finals.append((s, stream.final_audio, stream.final_end))
    stream.on_partial = lambda a, b: previews.append(a + b)
    frames = [frame((i + 1) / 20) for i in range(17)]
    for x in frames[:12]:
        stream.poll(x)
    assert stream.cut_at(9600)
    stream.poll(frames[12])
    assert len(finals) == 1 and previews[-1] == "今天去哪"
    assert not devices[0].streams[0].finals
    result.text += "玩？"
    for x in frames[13:]:
        stream.poll(x)
    stream.stop()
    assert [(s, t) for s, _, t in finals] == [("VRChat。", 9600), ("今天去哪玩？", 27200)]
    np.testing.assert_array_equal(np.concatenate([a for _, a, _ in finals]),
                                  np.concatenate(frames))
    assert stream.turn_cuts == stream.stream_finals == 1
    native, = devices[0].streams
    assert native.timestamps == "token"
    np.testing.assert_array_equal(np.concatenate(native.frames), np.concatenate(frames))


@pytest.mark.parametrize("invalid", [False, True])
def test_wait_for_commit_or_keep_unsplit_transcript(asr, monkeypatch, invalid):
    result = transcript("你好世界", (120, "你好"), (800, "你" if invalid else "世界"))
    simulate(monkeypatch, result, committed="你")
    stream = asr.stream(RollingConfig(live=False), channel="speaker")
    finals = []
    stream.on_final = finals.append
    for _ in range(12):
        stream.poll(frame())
    assert stream.cut_at(9600)
    stream.poll(frame())
    assert not finals
    stream.stop()
    assert finals == (["你好世界"] if invalid else ["你好", "世界"])


def test_two_late_turns_use_absolute_samples(asr, monkeypatch):
    result = transcript("甲说话乙回答丙加入", (100, "甲说话"), (700, "乙回答"), (1450, "丙加入"))
    simulate(monkeypatch, result)
    stream = asr.stream(RollingConfig(live=False), channel="speaker")
    lines = []
    stream.on_final = lambda s: lines.append((s, stream.final_end))
    for i in range(21):
        stream.poll(frame())
        if i in (11, 18):
            assert stream.cut_at(9600 if i == 11 else 22400)
    stream.stop()
    assert lines == [("甲说话", 9600), ("乙回答", 22400), ("丙加入", 33600)]
    assert stream.stream_samples == 33600


@pytest.mark.parametrize("mix", ["原始混音", ""])
@pytest.mark.parametrize("fail", [False, True])
def test_stereo_tracks_or_original_mix(asr, devices, monkeypatch, mix, fail):
    stream = asr.stream(RollingConfig(live=False), channel="speaker")
    stream.split = lambda audio: [Voice(-0.8, audio * 2), Voice(0.7, audio * 3)]
    lines = []
    stream.on_final = lambda s: lines.append((s, stream.final_pan, stream.final_more))
    texts = iter([mix, "蓝天白云真好看", "他正在打游戏"])

    def snapshot(native):
        if fail and len(devices[0].streams) == 2:
            raise RuntimeError("bad track")
        return transcript(next(texts))

    monkeypatch.setattr(Stream, "snapshot", snapshot)
    for _ in range(10):
        stream.poll(frame())
    stream.stop()
    expected = [("蓝天白云真好看", -0.8, True), ("他正在打游戏", 0.7, False)]
    fallback = [(mix, None, False)] if mix else []
    assert lines == (fallback if fail else expected)
    assert stream.worker_errors == 0 and len(devices) == 1
    assert all(s.language is None for s in devices[0].streams)


def test_text_hotwords_conservative_matching():
    words = TextHotwords(["小绫", "桐谷和人", "VRChat", "DeepSeek", "OBS Studio"])
    assert words.correct("你好，小玲！") == "你好，小绫！"
    assert words.correct("桐谷和仁") == "桐谷和人"
    assert words.correct("小玲昨天去了学校") == "小玲昨天去了学校"
    assert words.correct("你好小玲", chinese=False) == "你好小玲"
    assert words.correct("V R Chat 与 deep seek 和 obs studio") == (
        "VRChat 与 DeepSeek 和 OBS Studio")
    assert words.correct("DeepSeak / DeepSea / MyVRChat") == "DeepSeek / DeepSea / MyVRChat"
    assert words.correct("https://deepseek.com @vrchat") == "https://deepseek.com @vrchat"
    assert TextHotwords(["小绫", "小凌"]).correct("你好小玲") == "你好小玲"
    marked = TextHotwords(["小绫"], {"小绫": (0.3, 1.2)})
    assert marked.correct("小玲", seconds=0.6) == "小绫"
    assert marked.correct("小玲", seconds=3.0) == "小玲"
    assert marked.preview("小玲。", "", chinese=True) == ("", "小玲。")


def test_partial_hotword_stays_out_of_dictation():
    words = TextHotwords(["VRChat", "DeepSeek", "小绫"])
    assert words.preview("打开V R ", "Chat", chinese=True) == ("打开", "VRChat")
    assert words.preview("使用Deep ", "Seek", chinese=True) == ("使用", "DeepSeek")
    assert words.preview("使用Deap ", "", chinese=True) == ("使用", "Deap ")
    assert words.preview("使用Deap ", "Seek", chinese=True) == ("使用", "DeepSeek")
    assert words.preview("你好小", "玲", chinese=True) == ("你好", "小绫")
    assert words.preview("你好小玲今天", "", chinese=True) == ("你好小绫今天", "")


def test_lexicon_changes_between_sentences_only(asr, devices, monkeypatch):
    simulate(monkeypatch, transcript("打开V R Chat"))
    assert asr.set_hotwords(["VRChat"]) == 1
    assert not asr.supports_vocabulary and asr.supports_text_hotwords
    stream = asr.stream(RollingConfig(live=False, min_silence_ms=200))
    finals, partials = [], []
    stream.on_final = finals.append
    stream.on_partial = lambda a, b: partials.append(a + b)
    for _ in range(4):
        stream.poll(frame())
    asr.set_hotwords([])
    for value in (0, 0, 0.2, 0.2, 0.2, 0.2):
        stream.poll(frame(value))
    stream.stop()
    assert partials == finals == ["打开VRChat", "打开V R Chat"]
    assert len(devices[0].streams) == 2


def test_engine_routes_corrected_text_without_native_vocabulary(devices, tmp_path, monkeypatch):
    from unittest.mock import Mock

    from lcsay.engine import Engine

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr("lcsay.engine.models.asr_model_path", lambda *_: tmp_path / "fake.gguf")
    settings = Settings(asr_model="nemotron", asr_backend="cpu", source_lang="zh",
                        speaker_source_lang="ja", history_enabled=False, dictation_paste=True,
                        osc_enabled=False, hotword_enabled=True, hotwords="VRChat",
                        translate_enabled=False, caption_turn_end=False)
    engine = Engine(lambda: settings)
    engine.get_translator = Mock(return_value=SimpleNamespace(warmup=lambda: 0))
    engine._typing = Mock()
    engine.show_live_asr = Mock()
    engine.offer_partial = Mock()
    engine._record = Mock(return_value={})
    engine._dictation.follow = Mock()
    engine._dictation.put = Mock()
    engine._dictation.guard_window = Mock()
    engine._incr.feed = Mock()
    simulate(monkeypatch, transcript("打开V R Chat"))
    try:
        info = engine.load(warmup=False)
        assert info["native_streaming"] and info["hotword_support"]
        assert engine.asr.hotwords == ("VRChat",)
        engine._caption.begin()
        for _ in range(5):
            engine._caption.feed(frame())
        assert engine._caption.end() == ["打开VRChat"]
        engine._dictation.follow.assert_called_once_with("打开VRChat")
        engine._dictation.put.assert_called_once_with("打开VRChat")
        engine.show_live_asr.assert_called_once_with("打开VRChat")
        engine.offer_partial.assert_called_once_with("mic", "打开VRChat", "")
        assert engine._record.call_args.args[:2] == ("mic", "打开VRChat")
        assert engine._incr.feed.call_args.args[0] == "打开VRChat"
        settings.hotword_enabled = False
        assert engine.apply_hotwords()["count"] == 0
        assert engine._redecode(frame()) == "打开V R Chat"
        assert devices[0].streams[-1].language == "ja-JP"
    finally:
        engine.close()
