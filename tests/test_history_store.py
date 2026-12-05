"""会话历史的落盘层：会话汇总、录音清理、声纹与人物操作。"""

from __future__ import annotations

import numpy as np
import pytest

from lcsay.history_store import DAY_S, RATE, HistoryStore


@pytest.fixture()
def store(tmp_path):
    item = HistoryStore(tmp_path / "history")
    yield item
    item.close()


def tone(seconds: float) -> np.ndarray:
    return np.full(int(seconds * RATE), 0.1, np.float32)


def test_session_summary_and_search(store):
    sid = store.new_session(1000.0)
    mine = store.add_line(sid, "mic", "我说的话", ts=1001.0, seconds=2.0)
    theirs = store.add_line(sid, "speaker", "100% 对方的话", ts=1005.0, seconds=3.0)
    store.add_translation(mine, "first")
    store.add_translation(mine, "second")
    pid = store.new_person(sid)
    store.show_person(pid)
    store.update_line(theirs, person=pid, how="auto")

    (item,) = store.sessions()
    assert item["lines"] == 2 and item["ended"] == 1008.0
    assert store.line(mine)["dst"] == "first second"
    assert {s["kind"] for s in item["shares"]} == {"me", "person"}
    assert [s["id"] for s in store.sessions(search="100%")] == [sid]
    assert store.sessions(search="没这句") == []
    assert [s["id"] for s in store.sessions(person=pid)] == [sid]


def test_two_sessions_in_the_same_second_get_distinct_ids(store):
    assert store.new_session(1000.0) != store.new_session(1000.0)


def test_purge_by_age_keeps_text_pinned_sessions_and_voice_clips(store):
    now = 100 * DAY_S
    old, kept = store.new_session(1000.0), store.new_session(2000.0)
    a = store.add_line(old, "speaker", "旧", ts=1000.0)
    b = store.add_line(kept, "speaker", "留", ts=2000.0)
    store.save_audio(a, tone(1))
    store.save_audio(b, tone(1))
    store.set_pinned(kept, True)
    pid = store.new_person(old)
    store.rename_person(pid, "阿月")
    clip = store.add_print(pid, np.ones(4, np.float32), clip=tone(1))

    assert store.purge(30, 0, now=now) > 0
    assert store.line(a)["audio"] == "" and store.line(a)["src"] == "旧"
    assert store.load_audio(b) is not None
    assert store.file(f"voices/{clip}.wav").is_file()


def test_purge_by_size_drops_oldest_first(store):
    sid = store.new_session()
    ids = [store.add_line(sid, "mic", str(n), ts=1000.0 + n) for n in range(3)]
    for line in ids:
        store.save_audio(line, tone(1))
    one = store.line(ids[0])["audio_bytes"]
    store.purge(0, one * 2)
    assert [bool(store.line(i)["audio"]) for i in ids] == [False, True, True]


def test_delete_session_removes_strangers_but_keeps_library(store):
    sid = store.new_session()
    line = store.add_line(sid, "speaker", "x")
    stranger, friend = store.new_person(sid), store.new_person(sid)
    store.update_line(line, person=stranger)
    store.rename_person(friend, "朋友")
    store.delete_session(sid)
    assert store.person(stranger) is None
    assert store.person(friend) is not None


def test_merge_and_delete_person_rewrite_lines_and_parts(store):
    sid = store.new_session()
    line = store.add_line(sid, "speaker", "x")
    a, b = store.new_person(sid), store.new_person(sid)
    store.update_line(line, person=a, parts=[{"s": 0, "e": 10, "person": a, "how": "auto"}])
    store.add_print(a, np.ones(4, np.float32))
    store.merge_people(a, b)
    row = store.line(line)
    assert row["person"] == b and row["parts"][0]["person"] == b
    assert store.person(a) is None and len(store.prints(b)) == 1
    store.delete_person(b)
    row = store.line(line)
    assert row["person"] is None and row["parts"][0]["person"] is None
    assert store.prints() == []


def test_old_database_gets_numbers_and_numbers_are_never_reused(tmp_path):
    import sqlite3

    db = sqlite3.connect(tmp_path / "history.db")
    db.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY, started REAL NOT NULL, "
               "ended REAL NOT NULL, pinned INTEGER NOT NULL DEFAULT 0)")
    db.execute("INSERT INTO sessions VALUES('b', 20, 20, 0), ('a', 10, 10, 1)")
    db.commit()
    db.close()
    store = HistoryStore(tmp_path)
    assert [store.session(s)["number"] for s in ("a", "b")] == [1, 2]
    third = store.new_session()
    assert store.session(third)["number"] == 3
    store.delete_session(third)
    assert store.session(store.new_session())["number"] == 4
    store.close()
    again = HistoryStore(tmp_path)
    assert again.session("a")["number"] == 1 and again.session("a")["title"] == ""
    again.close()
