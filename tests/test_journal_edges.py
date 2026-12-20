"""会话记录的边角：换房间、名单、声纹模型加载失败、任务出错、清理。"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from lcsay import journal as journal_mod
from lcsay.journal import Journal
from lcsay.settings import Settings


def make(tmp_path, monkeypatch, **kw):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    events: list = []
    settings = Settings(history_enabled=True, **kw)
    made = Journal(lambda: settings, emit=lambda n, p: events.append(n),
                   root=tmp_path / "history")
    return made, settings, events


def room(world="世界", arrived=100.0, present=2, players=("甲", "乙")):
    return SimpleNamespace(world=world, arrived_at=arrived, present=present, players=players)


def test_world_visits_and_members(tmp_path, monkeypatch):
    made, settings, events = make(tmp_path, monkeypatch)
    monkeypatch.setattr(made.roster, "room", lambda: room())
    made._on_room(room(), [])                           # 还没说过话：不记
    made.line("mic", "你好")
    assert not made._record_world(room(world=""))
    made._on_room(room(), [])
    made._on_room(room(present=3), [])
    settings.vrchat_events_enabled = True
    made._on_room(room(present=3), [(10**12, "join", "丙"), (0.0, "leave", "早")])
    made._on_room(room("另一个", 200.0), [])
    assert "history_changed" in events
    made.close()
    made._on_room(room(), [])                           # 关了之后不记


def test_model_loading_failures(tmp_path, monkeypatch):
    made, _settings, events = make(tmp_path, monkeypatch)
    _settings.speaker_embed = "zh"          # 库里存的声纹也是中文版的：不用重算，直接加载
    monkeypatch.setattr(journal_mod.speaker_models, "status", lambda *_a: {"installed": False})
    assert made.models() is None
    made._identify(1, np.zeros(10, np.float32), True)
    made._identify(1, np.zeros(10, np.float32), True)
    assert events.count("speaker_model_needed") == 1
    made.reidentify("s", True, lambda *_a: None, lambda: False)

    def broken(*_a, **_k):
        raise RuntimeError("bad file")

    monkeypatch.setattr(journal_mod.speaker_models, "status", lambda *_a: {"installed": True})
    monkeypatch.setattr(journal_mod, "VoiceModels", broken)
    assert made.models() is None and made.models() is None
    made.reset_models()
    monkeypatch.setattr(journal_mod, "VoiceModels", lambda *_a, **_k: "model")
    assert made.models() == "model"
    made.drop_models()
    made.close()


def test_errors_never_reach_the_caller(tmp_path, monkeypatch):
    made, _settings, events = make(tmp_path, monkeypatch, history_keep_days=1)
    number = made.line("mic", "你好")

    def broken(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(made.store, "add_line", broken)
    assert made.line("mic", "再见") is None
    monkeypatch.setattr(made.store, "set_translation", broken, raising=False)
    made.translated(number, "hi")
    made.translated(None, "hi")
    monkeypatch.setattr(made.store, "purge", lambda *_a: 5 << 20)
    made.maintain()
    made.backfill()
    made._submit(("audio", number, "mic", np.zeros(16000, np.float32)))
    assert made.wait_idle()
    monkeypatch.setattr(made.store, "purge", broken)
    made.maintain()
    assert made.wait_idle()
    made._labels([999999])
    made._labels([number])
    assert "history_changed" in events
    made.close()
    made.line("mic", "关了")
    made._submit(("purge",))


def test_backfill_and_split_skips(tmp_path, monkeypatch):
    made, _settings, events = make(tmp_path, monkeypatch, speaker_id_all=True)
    number = made.line("speaker", "hello")
    monkeypatch.setattr(made, "book", lambda: SimpleNamespace(
        backfill=lambda *_a: [number], match_parts=lambda *_a: None))
    made._backfill()
    pcm = np.zeros(16000, np.float32)
    nothing = SimpleNamespace(split=lambda *_a, **_k: [])
    made._split(number, pcm, nothing, made.book(), True, True)
    monkeypatch.setattr(journal_mod, "make_part",
                        lambda span: {"kind": "voice", "s": 0, "e": 10, "person": None})
    spans = SimpleNamespace(split=lambda *_a, **_k: [SimpleNamespace(kind="voice")])
    made._transcribe = lambda _pcm: "一段"
    made._split(number, pcm, spans, made.book(), True, True)
    made._split(999999, pcm, spans, made.book(), False, False)
    assert "history_changed" in events
    made.close()
