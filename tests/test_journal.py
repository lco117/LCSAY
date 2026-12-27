"""会话记录服务与引擎接线。"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from lcsay import speakers
from lcsay.history_store import RATE
from lcsay.journal import Journal
from lcsay.playback import Player
from lcsay.settings import Settings
from lcsay.voiceprint import STATUS_MULTI, Analysis, Span

VEC = np.array([1.0, 0.0], np.float32)


class FakeModels:
    def __init__(self):
        self.status = ""
        self.analysed = 0

    def analyse(self, x, loose=False):
        self.analysed += 1
        return Analysis(3.0, self.status, None if self.status else VEC)

    def split(self, x, should_stop=None, loose=False):
        return [Span(0, len(x) // 2, "voice", 2.0, VEC)]


def make(tmp_path, **kw):
    kw.setdefault("record_consent", True)
    kw.setdefault("voiceprint_consent", True)
    settings = Settings(**kw)
    events: list = []
    journal = Journal(lambda: settings, emit=lambda n, p: events.append((n, p)),
                      transcribe=lambda x: "切出段", root=tmp_path / "history")
    fake = FakeModels()
    journal._models = fake
    journal._span = lambda pcm: (0, len(pcm))
    return journal, settings, events, fake


def speech():
    return np.full(3 * RATE, 0.1, np.float32)


def test_disabled_history_records_nothing(tmp_path):
    journal, *_ = make(tmp_path, history_enabled=False)
    assert journal.line("speaker", "x", speech()) is None
    assert not (tmp_path / "history").exists()


def test_audio_off_by_default_and_mic_never_identified(tmp_path):
    journal, settings, _events, fake = make(tmp_path)
    assert settings.history_audio is False and settings.speaker_id_enabled is False
    settings.speaker_id_enabled = True
    line = journal.line("mic", "我说的", speech())
    assert journal.wait_idle()
    assert journal.store.line(line)["audio"] == "" and fake.analysed == 0
    journal.close()


def test_a_line_is_dated_when_it_was_said(tmp_path, monkeypatch):
    """等静音、识别用掉的时间不算进去，声音开头的空白也不算。"""
    from types import SimpleNamespace

    from lcsay import journal as module
    from lcsay.stream_asr import SAID_AGO_MAX_S, said_ago

    rolling = SimpleNamespace(final_end=10 * RATE, fed=int(11.5 * RATE))
    assert said_ago(rolling) == 1.5
    rolling.fed = 900 * RATE
    assert said_ago(rolling) == SAID_AGO_MAX_S and said_ago(None) == 0.0 == said_ago(object())

    journal, _settings, _events, _fake = make(tmp_path, history_audio=True)
    monkeypatch.setattr(module.time, "time", lambda: 1000.0)
    journal._span = lambda pcm: (RATE // 2, len(pcm) - RATE)
    line = journal.line("speaker", "一", speech(), ago=1.5)
    assert journal.wait_idle()
    row = journal.store.line(line)
    assert row["ts"] == pytest.approx(1000.0 - 1.5 - 3.0 + 0.5)
    assert row["seconds"] == pytest.approx(1.5) == len(journal.store.load_audio(line)) / RATE
    journal.close()


def test_speaker_lines_are_labelled_and_multi_lines_split(tmp_path):
    journal, _settings, events, fake = make(tmp_path, history_audio=True, speaker_id_enabled=True,
                                            speaker_new_after=2)     # 默认攒够 3 句才编号
    journal.line("speaker", "一", speech())
    journal.line("speaker", "二", speech())
    assert journal.wait_idle()
    labels = [p for n, p in events if n == "speaker_label"]
    assert [p["src"] for p in labels] == ["一", "二"] and labels[0]["number"] == 1
    fake.status = STATUS_MULTI
    mixed = journal.line("speaker", "混在一起", speech())
    assert journal.wait_idle()
    (part,) = journal.store.line(mixed)["parts"]
    assert part["person"] == labels[0]["person"] and part["text"] == "切出段"
    journal.close()


def test_engine_links_translation_to_the_recorded_line(tmp_path):
    from lcsay.engine import Engine

    settings = Settings(osc_enabled=False)
    engine = Engine(lambda: settings)
    engine.journal = Journal(lambda: settings, root=tmp_path / "history")
    fed: list = []
    engine.feed_sentence = lambda *a, **k: fed.append((a, k))
    engine._on_speaker_final("こんにちは", speech(), 12.0)
    ((_args, kwargs),) = fed
    line = kwargs["meta"]["line"]
    engine._on_published("你好", "こんにちは", {"channel": "speaker", "line": line})
    assert engine.journal.store.line(line)["dst"] == "你好"
    engine.journal.close()


def test_pause_holds_position_and_volume_scales():
    class Stream:
        def start(self):
            pass

        stop = abort = close = start

    player = Player(opener=lambda _cb: Stream())
    player.volume = 0.5
    player.play(np.ones(1600, np.float32))
    out = np.zeros((400, 1), np.float32)
    player._fill(out, 400)
    assert out[0, 0] == 0.5
    player.pause()
    player._fill(out, 400)
    assert player.paused and out.max() == 0 and player.position == 400 / 16000
    player.resume()
    player._fill(out, 400)
    assert player.position == 800 / 16000


def test_seek_moves_the_play_position():
    class Stream:
        def start(self):
            pass

        stop = abort = close = start

    player = Player(opener=lambda _cb: Stream())
    assert not player.seek(1.0)                         # 没在放
    player.play(np.ones(16000, np.float32))
    assert player.seek(0.25) and player.position == 0.25
    assert player.seek(99) and player.position < player.duration    # 越界停在末尾之前
    assert player.seek(-5) and player.position == 0.0


def test_mic_monitor_passes_audio_and_mutes_speaker_channel():
    streams = []

    class Stream:
        def __init__(self, callback):
            self.callback, self.open = callback, True

        def start(self):
            pass

        def stop(self):
            self.open = False

    def mic(_device, on_chunk, blocksize_16k):
        streams.append(Stream(on_chunk))
        return streams[-1]

    def out(callback):
        streams.append(Stream(callback))
        return streams[-1]

    player = Player(opener=out)
    assert player.start_monitor(None, mic_factory=mic) and player.suppressing
    streams[0].callback(np.full(100, 0.5, np.float32))
    heard = np.zeros((200, 1), np.float32)
    streams[1].callback(heard, 200)
    assert heard[0, 0] == 0.5 and heard[150, 0] == 0
    player.stop_monitor()
    assert not player.monitoring and not any(s.open for s in streams)


def test_playback_mutes_speaker_channel(monkeypatch):
    from lcsay.engine import Engine

    class Stream:
        def start(self):
            pass

        stop = abort = close = start

    engine = Engine(lambda: Settings())
    engine.player = Player(opener=lambda callback: Stream())
    seen: list = []
    engine._speaker_rolling = SimpleNamespace(feed=lambda c: seen.append(float(np.abs(c).max())))
    engine._on_speaker_audio(np.ones(16, np.float32))
    assert engine.player.play(np.ones(RATE, np.float32))
    engine._on_speaker_audio(np.ones(16, np.float32))
    assert seen == [pytest.approx(1.0), 0.0]
    engine.player.stop()


def test_names_from_name_tags_reach_the_history_and_the_subtitle(tmp_path):
    journal, settings, events, _fake = make(tmp_path)       # 没开说话人识别也照样记
    line = journal.line("speaker", "你好", speech())
    journal.tag(line, "Alice", True)
    assert journal.wait_idle()
    assert journal.store.person(journal.store.line(line)["person"])["name"] == "Alice"
    assert [p["name"] for n, p in events if n == "speaker_label"] == ["Alice"]
    settings.vrchat_events_enabled = False                  # 不让记别人的名字
    line = journal.line("speaker", "再见", speech())
    journal.tag(line, "Alice", True)
    assert journal.wait_idle()
    assert journal.store.line(line)["person"] is None
    journal.close()


def test_the_only_other_person_is_kept_in_the_history(tmp_path):
    speakers.forget_piles()
    journal, _settings, events, fake = make(tmp_path, speaker_id_enabled=True)
    fake.analyse = lambda x, loose=False: Analysis(0.5, "short", None)
    line = journal.line("speaker", "嗯", speech())
    journal.tag(line, "Alice", False, {}, "", only=True)  # 没看到牌子亮，太短也认不出声音
    assert journal.wait_idle()
    row = journal.store.line(line)
    assert journal.store.person(row["person"])["name"] == "Alice" and row["how"] == "room"
    assert [(p["name"], p["how"]) for n, p in events if n == "speaker_label"] == [("Alice", "room")]
    assert journal.store.prints() == []
    journal.close()


def test_a_name_tag_that_does_not_fit_the_voice_is_taken_back(tmp_path):
    speakers.forget_piles()
    journal, _settings, events, fake = make(tmp_path, speaker_id_enabled=True)
    voice = [np.array([0.0, 1.0], np.float32)]
    fake.analyse = lambda x, loose=False: Analysis(3.0, "", voice[0])
    for text in ("我是 Bobby", "对，是我"):                      # 对上两次，才算认得他的声音
        first = journal.line("speaker", text, speech())
        journal.tag(first, "Bobby", True, {"Bobby": 1.0})
    assert journal.wait_idle()
    assert journal.store.person(journal.store.line(first)["person"])["name"] == "Bobby"
    voice[0] = VEC                                          # 换了个人说，亮着的还是身后的 Bobby
    second = journal.line("speaker", "我不是", speech())
    journal.tag(second, "Bobby", True, {"Bobby": 1.0})
    assert journal.wait_idle()
    assert journal.store.line(second)["person"] is None
    taken = {"name": "", "line": second, "src": "我不是", "final": True}
    assert ("speaker_name_guess", taken) in events          # 字幕上刚标的名字撤掉
    journal.close()
