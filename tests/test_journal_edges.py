"""会话记录的边角：换房间、名单、声纹模型加载失败、任务出错、清理。"""

from __future__ import annotations

import threading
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


def test_a_stuck_disk_does_not_hold_up_recognition_or_reading(tmp_path, monkeypatch, caplog):
    """一次提交卡住时：句号照给、界面照样读得到；放开之后按先后补上，译文和名字不挂错句。"""
    made, _settings, _events = make(tmp_path, monkeypatch, vrchat_events_enabled=True)
    monkeypatch.setattr(journal_mod, "WRITE_WAIT_S", 0.05)
    monkeypatch.setattr(journal_mod, "SLOW_WRITE_S", 0.0)
    made._span = lambda pcm: (0, len(pcm))
    first = made.line("mic", "先说的")
    assert made.wait_idle()
    store, stuck, free = made.store, threading.Event(), threading.Event()
    real = store._run

    def run(sql, args=()):
        with store._lock:                               # 提交时一直占着写库的锁
            if sql.startswith("INSERT INTO lines") and not free.is_set():
                stuck.set()
                assert free.wait(20)
            return real(sql, args)

    monkeypatch.setattr(store, "_run", run)
    before = store.revision
    second = made.line("speaker", "卡住的", np.zeros(16000, np.float32))
    assert stuck.wait(5)
    third = made.line("speaker", "后面的")
    made.translated(second, "stuck")
    made.tag(second, "甲", True)
    assert (second, third) == (first + 1, first + 2)
    assert [row["src"] for row in store.lines(made.session)] == ["先说的"]
    assert store.people() == [] and store.revision == before
    assert store.sessions()[0]["sample"] == ["先说的"]           # 卡片汇总也不等
    assert not made.wait_idle(0.05)
    free.set()
    assert made.wait_idle()
    rows = {row["id"]: row for row in store.lines(made.session)}
    assert [rows[n]["src"] for n in (first, second, third)] == ["先说的", "卡住的", "后面的"]
    assert rows[second]["dst"] == "stuck" and rows[third]["dst"] == ""
    assert store.person(rows[second]["person"])["name"] == "甲" and not rows[third]["person"]
    assert store.revision != before and store.sessions()[0]["lines"] == 3
    assert "多半是硬盘忙" in caplog.text and "卡住的" not in caplog.text
    made.close()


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
