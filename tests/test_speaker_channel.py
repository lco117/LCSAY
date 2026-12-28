"""第二路（系统声音）：投递、收尾、门限只作用于麦克风。"""
from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np

from lcsay.engine import CaptionService, Engine, rolling_config
from lcsay.settings import Settings
from lcsay.stream_asr import RollingConfig
from lcsay.vrchat_log import Room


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


# ---------- 热键 = 开关（界面层：不碰真声卡，只看它下了什么命令） ----------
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


def _press(qtbot, tmp_path, monkeypatch, active: bool, ok: bool = True):
    """按一下扬声器热键，等后台线程把话说完，返回 (引擎, 事件列表)。"""
    from lcsay.ui.context import AppContext
    from lcsay.ui.controllers import SpeakerController

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ctx = AppContext(Settings())
    ctx.engine = _StubEngine(active, ok)
    events: list[tuple[str, dict]] = []
    ctx.bridge.engine_event.connect(lambda name, payload: events.append((name, payload)))
    controller = SpeakerController(ctx)
    controller.toggle()
    qtbot.waitUntil(lambda: any(n == "speaker_state" for n, _p in events), timeout=3000)
    return ctx.engine, events


def test_speaker_hotkey_starts_and_opens_the_window(qtbot, tmp_path, monkeypatch):
    """第一次按：先叫出固定窗口，再开始采集。"""
    engine, events = _press(qtbot, tmp_path, monkeypatch, active=False)
    assert engine.calls == ["begin"]
    assert [n for n, _p in events] == ["speaker_pin_open", "speaker_state"]
    assert events[-1][1]["on"] is True


def test_speaker_hotkey_second_press_only_pauses(qtbot, tmp_path, monkeypatch):
    """再按一次只停识别：窗口不动（没有 pin_open 事件），状态写「关」。"""
    engine, events = _press(qtbot, tmp_path, monkeypatch, active=True)
    assert engine.calls == ["end"]
    assert "speaker_pin_open" not in [n for n, _p in events]
    assert events[-1][1]["on"] is False


def test_speaker_hotkey_reports_failure_and_keeps_state_off(qtbot, tmp_path, monkeypatch):
    _engine, events = _press(qtbot, tmp_path, monkeypatch, active=False, ok=False)
    assert [n for n, _p in events] == ["speaker_pin_open", "error", "speaker_state"]
    assert events[-1][1]["on"] is False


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
    """两条通道的滚动解码参数是同一份：同一句话在两个窗口里出字一样快。
    只有定稿静音各用各的（扬声器用「句界静音」，游戏语音的停顿习惯和人说话不同），
    找回被盖掉的话、停在句号上就不听语气只在扬声器这边做，短句不听语气只在麦克风这边。"""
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
        assert engine._speaker_rolling.cfg.min_silence_ms == settings.speaker_vad_silence_ms
        expected.min_silence_ms = float(settings.speaker_vad_silence_ms)
        expected.rescue_lost = True             # 几个人抢话只在这一路有
        expected.long_s = 4.5                   # 窗口上限 9 秒的一半：说得太长时在句号处断
        assert engine._speaker_rolling.cfg == expected
        caption = CaptionService(engine)
        caption.begin(deliver=False)
        try:
            assert caption._rolling is not None
            assert caption._rolling.cfg.min_silence_ms == 500
            expected.min_silence_ms, expected.rescue_lost = 500.0, False
            expected.trust_stop = False         # 自己说话停在句号上也照旧听语气
            expected.hold_from_ms = 1000.0      # 听语气断句：短句听不准，麦克风这边不问
            assert caption._rolling.cfg == expected
        finally:
            caption.end()
    finally:
        engine.end_speaker()


def test_live_caption_off_falls_back_to_vad_segments(monkeypatch):
    settings = Settings()
    settings.live_caption = settings.speaker_partial_translate = False  # 边听边翻也要边听边识别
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
    engine.feed_sentence = lambda text, stt_ms=None, channel="mic", **_: delivered.append(
        (text, channel))
    engine._on_speaker_final("  一句定稿的话  ")
    assert delivered == [("一句定稿的话", "speaker")]
    name, payload = events[-2]
    assert name == "speaker_caption" and payload["final"] is True
    assert events[-1][0] == "asr" and events[-1][1]["channel"] == "speaker"


def test_in_a_room_for_two_the_other_person_is_named_while_speaking(monkeypatch):
    engine, events, settings = make_engine()
    engine.feed_sentence = lambda *_a, **_k: None
    settings.speaker_id_enabled = settings.voiceprint_consent = True
    settings.history_enabled = False                # 后台记历史会改掉后面用例的认人设置
    room = [Room("猫咖", ("阿月",), 1.0)]
    monkeypatch.setattr(engine.journal.roster, "room", lambda: room[0])

    def names() -> list[tuple[str, bool]]:
        got = [(p["name"], p["final"]) for n, p in events if n == "speaker_name_guess"]
        events.clear()
        return got

    engine._on_speaker_partial("你好", "")
    engine._on_speaker_final("你好呀")
    assert names() == []                            # 听的是整个系统：说不定是别的程序里的人
    engine._speaker_only = "VRChat.exe"
    engine._on_speaker_partial("你好", "")
    engine._on_speaker_final("你好呀")
    assert names() == [("阿月", False), ("阿月", True)]
    engine._on_speaker_partial("我", "")
    room[0] = Room("猫咖", ("Bob", "阿月"), 1.0)
    engine._on_speaker_final("我也来了")
    assert names() == [("阿月", False), ("", True)]       # 说到一半进来了别人：撤回
    engine._on_speaker_final("人多了")
    assert names() == []


def test_the_next_speaker_is_named_only_after_the_line_is_final():
    """边说边认人要等这一行定稿才往下走，否则新的人名会标到这一行上。"""
    engine, events, _ = make_engine()
    engine.feed_sentence = lambda *_a, **_k: None
    engine._live_speaker = SimpleNamespace(finished=lambda: events.append(("next", {})))
    for text in ("一句定稿的话", ""):
        events.clear()
        engine._on_speaker_final(text)
        assert [name for name, _ in events][:2] == ["speaker_caption", "next"]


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
def test_pin_style_comes_from_settings():
    from lcsay.ui.pins import pin_style_from

    settings = Settings()
    settings.speaker_pin_font_size = 15
    settings.speaker_pin_line_height = 26
    settings.speaker_pin_theme = "light"
    settings.speaker_pin_width = 640
    settings.speaker_pin_height = 320
    style = pin_style_from(settings)
    assert style.font_size == 15
    assert style.line_height == 26
    assert style.theme == "light"
    assert (style.width, style.height) == (640, 320)


def test_window_style_change_is_persisted(qtbot, tmp_path, monkeypatch):
    from lcsay.pin_model import PinStyle
    from lcsay.ui.context import AppContext
    from lcsay.ui.controllers import ensure_controllers
    from lcsay.ui.pins import SpeakerPinController

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ctx = AppContext(Settings())
    ensure_controllers(ctx)
    changed: list[str] = []
    ctx.settings_changed.connect(changed.append)
    controller = SpeakerPinController(ctx)
    controller._on_style_change(PinStyle(font_size=18, line_height=30, opacity=0.8,
                                         show_time=False, show_scrollbar=False,
                                         theme="dark", history_limit=50,
                                         width=700, height=360))
    s = ctx.settings
    assert s.speaker_pin_font_size == 18
    assert s.speaker_pin_line_height == 30
    assert s.speaker_pin_opacity == 0.8
    assert s.speaker_pin_show_time is False
    assert s.speaker_pin_show_scrollbar is False
    assert s.speaker_pin_theme == "dark"
    assert s.speaker_pin_history_limit == 50
    assert (s.speaker_pin_width, s.speaker_pin_height) == (700, 360)
    assert changed == ["speaker_pin_font_size"]      # 设置页那几项跟着刷新
    assert ctx._save_timer.isActive()                # 并排队落盘
    controller.close()


def test_speaker_gate_silences_quiet_audio_but_shows_real_level():
    engine, _events, settings = make_engine()
    settings.speaker_gate_db = -40
    heard: list[float] = []

    class Rolling:
        def feed(self, chunk):
            heard.append(float(np.abs(chunk).max()))

    engine._speaker_rolling = Rolling()
    engine._on_speaker_audio(np.full(1024, 0.002, dtype=np.float32))     # 约 -54 dB：丢
    assert heard == [0.0] and engine.speaker_rms > 0                     # 电平条仍看得到
    engine._on_speaker_audio(np.full(1024, 0.2, dtype=np.float32))       # 约 -14 dB：放行
    assert heard[-1] == np.float32(0.2)
    settings.speaker_gate_db = -100                                       # 最左端：不过滤
    engine._speaker_gate.reset()
    engine._on_speaker_audio(np.full(1024, 0.002, dtype=np.float32))
    assert heard[-1] == np.float32(0.002)


def test_old_default_sentence_silence_follows_the_new_default():
    from lcsay.settings import Settings

    assert Settings.from_dict({"config_version": 8, "speaker_vad_silence_ms": 450}
                              ).speaker_vad_silence_ms == 200
    assert Settings.from_dict({"config_version": 8, "speaker_vad_silence_ms": 900}
                              ).speaker_vad_silence_ms == 900
    assert Settings.from_dict({"config_version": 9, "speaker_vad_silence_ms": 450}
                              ).speaker_vad_silence_ms == 450


def test_own_playback_does_not_move_subtitles_or_look_at_name_tags():
    engine, events, settings = make_engine()
    settings.spatial_mark = settings.spatial_read_name = True
    heard: list[float] = []
    looked: list[float] = []
    engine._speaker_rolling = SimpleNamespace(feed=lambda c: heard.append(float(np.abs(c).max())))
    engine._names = SimpleNamespace(hear=looked.append, quiet=lambda: looked.append(-9.0))
    engine._spatial_pan.shown = None

    def chunk(left, right):
        engine._spatial.feed(left, right, 0.064)
        engine._on_speaker_audio(np.full(1024, 0.2, dtype=np.float32))

    chunk(0.3, 0.1)                                     # 左边的人在说
    before = engine._spatial_pan.shown
    assert before < 0 and len(looked) == 1
    engine.player = SimpleNamespace(suppressing=True)   # 软件自己在放声音，正中间
    count = len(events)
    for _ in range(20):
        chunk(0.5, 0.5)
    assert heard[-1] == 0.0 and engine.speaker_rms > 0
    assert engine._spatial_pan.shown == before and len(events) == count and len(looked) == 1


def test_name_tags_are_never_looked_for_in_other_programs():
    engine, _events, settings = make_engine()
    for apps, program in (("", "VRChat.exe"), ("vrchat.exe", "VRChat.exe"),
                          ("Discord.exe|VRChat.exe", "VRChat.exe"), ("vlc.exe", "vlc.exe"),
                          ("chrome.exe", ""), ("chrome.exe|vlc.exe", "")):
        settings.speaker_process = apps
        assert engine._name_program() == program, apps
    settings.speaker_process = "chrome.exe"
    settings.spatial_read_name = True
    looked: list[float] = []
    engine._speaker_rolling = SimpleNamespace(feed=lambda _c: None)
    engine._names = SimpleNamespace(hear=looked.append, quiet=lambda: looked.append(-9.0))
    engine._spatial.feed(0.3, 0.1, 0.064)
    engine._on_speaker_audio(np.full(1024, 0.2, dtype=np.float32))
    assert engine._name_roster() == () and looked == []


def test_says_so_once_when_the_game_window_cannot_be_seen():
    engine, events, _settings = make_engine()
    frames = iter([None] * 4 + ["画面"] + [None] * 12)
    engine._name_view = SimpleNamespace(grab=lambda _program: next(frames))
    assert [engine._name_frame() for _ in range(5)] == [None] * 4 + ["画面"]
    assert events == []                                         # 偶尔几次拿不到不算
    for _ in range(12):
        engine._name_frame()
    assert [name for name, _data in events] == ["info"]         # 只说一次
    assert "VRChat.exe" in events[0][1]["message"]


def test_name_reading_recovers_once_the_model_is_downloaded(monkeypatch):
    engine, events, _settings = make_engine()
    ready: list[str] = []

    def small_ocr(threads, det_limit):
        if not ready:
            raise RuntimeError("没有模型")
        return "ocr"

    monkeypatch.setattr(engine, "small_ocr", small_ocr)
    assert engine._name_engine() is None and engine._name_engine() is None
    assert [name for name, _data in events] == ["error"]        # 只说一次
    ready.append("下好了")
    engine.sync_ocr_packs()                                     # 下载完界面会调
    assert engine._name_engine() == "ocr"


def test_direction_and_name_follow_the_line_without_live_captions(monkeypatch):
    """没开实时字幕：一句切出来时就记下方位和名牌，字认出来再挂上，不受后一个人影响。"""
    engine, events, settings = make_engine()
    settings.spatial_mark = settings.spatial_read_name = True
    jobs: list[SimpleNamespace] = []
    named: list[tuple] = []
    cuts = iter(("甲的名牌", "乙的名牌"))
    queue = SimpleNamespace(submit=lambda _c, pcm, meta: jobs.append(
        SimpleNamespace(pcm=pcm, meta=meta)))
    monkeypatch.setattr(engine, "_ensure_asr_queue", lambda: queue)
    monkeypatch.setattr(engine, "_record", lambda *_a: {"meta": {"line": 7}})
    monkeypatch.setattr(engine, "feed_sentence", lambda *_a, **_k: None)
    monkeypatch.setattr(engine, "mark_overlap", lambda *_a: None)
    engine._names = SimpleNamespace(
        hear=lambda _p: None, quiet=lambda: None, cut=lambda: next(cuts),
        finish=lambda line, src, sentence, only: named.append((line, src, sentence, only)))
    engine._speaker_seg = FakeSegmenter([FakeSegment()])
    for left, right in ((0.3, 0.1), (0.1, 0.3)):            # 甲在左边说完，乙马上在右边说
        engine._spatial.feed(left, right, 0.064)
        engine._on_speaker_audio(np.full(1024, 0.2, dtype=np.float32))
    assert not [name for name, _data in events if name == "speaker_spatial"]
    for job in jobs:
        engine._on_asr_result("speaker", job, SimpleNamespace(text="你好。"))
    spots = [data for name, data in events if name == "speaker_spatial"]
    assert [spot["pan"] < 0 for spot in spots] == [True, False]
    assert all(spot["final"] and spot["line"] == 7 for spot in spots)
    assert named == [(7, "你好。", "甲的名牌", ""), (7, "你好。", "乙的名牌", "")]


def test_a_room_for_two_is_checked_when_the_sentence_is_cut(monkeypatch):
    """没开实时字幕：房间里有谁按说话那会儿算，字认出来时有人进出都不影响。"""
    engine, events, settings = make_engine()
    settings.spatial_read_name = True
    settings.history_enabled = False                # 后台记历史会改掉后面用例的认人设置
    engine._speaker_only = "VRChat.exe"
    jobs: list[SimpleNamespace] = []
    queue = SimpleNamespace(submit=lambda _c, pcm, meta: jobs.append(
        SimpleNamespace(pcm=pcm, meta=meta)))
    monkeypatch.setattr(engine, "_ensure_asr_queue", lambda: queue)
    monkeypatch.setattr(engine, "feed_sentence", lambda *_a, **_k: None)
    then = time.time() - 60
    for room in (Room("猫咖", ("阿月",), then), Room("猫咖", ("Bob", "阿月"), then),
                 Room("猫咖", ("阿月",), then, changed_at=time.time() - 1)):    # Bob 刚走
        monkeypatch.setattr(engine.journal.roster, "room", lambda room=room: room)
        engine._submit_segment(FakeSegment())
    monkeypatch.setattr(engine.journal.roster, "room", Room)
    named = []
    for job in jobs:
        events.clear()
        engine._on_asr_result("speaker", job, SimpleNamespace(text="你好。"))
        named.append([p["name"] for n, p in events if n == "speaker_name_guess"])
    assert named == [["阿月"], [], []]


def test_new_language_packs_reach_name_reading_without_a_restart(monkeypatch):
    engine, _events, _settings = make_engine()
    got: list[tuple[str, dict]] = []
    monkeypatch.setattr("lcsay.ocr_models.installed_packs", lambda: {"ko": 1})
    engine._name_ocr = SimpleNamespace(set_packs=lambda packs: got.append(("名牌", packs)))
    engine.sync_ocr_packs()                         # 没开过屏幕翻译，只有认名牌那一份
    engine._ocr_engine = SimpleNamespace(set_packs=lambda packs: got.append(("屏幕", packs)))
    engine.sync_ocr_packs()
    assert got == [("名牌", {"ko": 1}), ("屏幕", {"ko": 1}), ("名牌", {"ko": 1})]
    engine.unload_ocr_models()
    assert engine._name_ocr is None and engine._ocr_engine is None


def test_listening_defaults_also_reach_people_who_update():
    fresh = Settings()
    assert fresh.speaker_partial_translate and fresh.speaker_split_voices
    assert fresh.speaker_show_name
    off = {"speaker_partial_translate": False, "speaker_show_name": False}
    for version in (0, 6, 7, 9, 14):
        old = Settings.from_dict({**off, "config_version": version})
        assert old.speaker_partial_translate and old.speaker_show_name, version
        assert old.speaker_split_voices                     # 旧版没有这一项，跟新默认
    mine = Settings.from_dict({**old.to_storage_dict(), **off, "speaker_split_voices": False})
    assert not (mine.speaker_partial_translate or mine.speaker_show_name
                or mine.speaker_split_voices)               # 更新之后自己关掉的，不再打开
