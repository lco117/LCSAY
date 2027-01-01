"""会话历史的落盘层：会话汇总、录音清理、声纹与人物操作。"""

from __future__ import annotations

import sqlite3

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
    (found,) = store.sessions(search="对方的话", hits=True)
    assert found["hits"] == 1 and found["hit"][0] == "100% 对方的话"
    assert "hits" not in store.sessions(search="对方的话")[0]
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


def _wav_bytes(tmp_path, seconds: float) -> bytes:
    from lcsay.history_store import write_wav
    path = tmp_path / "x.wav"
    write_wav(path, tone(seconds))
    return path.read_bytes()


def test_import_session_maps_people_and_keeps_audio(store, tmp_path):
    meta = {"started": 5000.0, "ended": 5010.0, "title": "导入的", "uid": "u-1"}
    lines = [
        {"ts": 5001.0, "channel": "speaker", "src": "你好", "dst": "hello", "seconds": 1.0,
         "person": "7", "how": "auto", "parts": [{"s": 0, "e": 5, "person": "7", "vec": "AA=="}],
         "wav": _wav_bytes(tmp_path, 1.0)},
        {"ts": 5003.0, "channel": "mic", "src": "我", "seconds": 0.5, "person": None},
    ]
    sid = store.import_session(meta, lines, {"7": "小王"})
    got = store.lines(sid)
    assert [r["src"] for r in got] == ["你好", "我"]
    person = store.person(got[0]["person"])
    assert person["name"] == "小王" and person["number"] > 0 and person["library"] == 0
    assert got[0]["parts"][0]["person"] == got[0]["person"]
    assert "vec" not in got[0]["parts"][0] and got[0]["vec"] is None
    assert len(store.load_audio(got[0]["id"])) == RATE
    assert store.session(sid)["title"] == "导入的"
    assert store.has_session_uid("u-1")
    assert not store.has_session_uid("u-2")
    again = store.import_session(meta, lines[1:], {})
    assert again != sid
    assert store.session(again)["number"] > store.session(sid)["number"]


def test_import_session_rolls_back_on_bad_line(store, tmp_path):
    meta = {"started": 6000.0, "uid": "u-bad"}
    good = {"ts": 6001.0, "channel": "mic", "src": "a", "wav": _wav_bytes(tmp_path, 0.5)}
    with pytest.raises(KeyError):
        store.import_session(meta, [good, {"channel": "mic"}], {})
    assert store.sessions() == []
    assert not (store.root / "audio").exists() or not any((store.root / "audio").rglob("*.wav"))


def test_session_uid_is_stable_for_local_sessions(store):
    sid = store.new_session(1234.5)
    row = store.session(sid)
    assert HistoryStore.session_uid(row) == f"{sid}-1234500"
    assert store.has_session_uid(f"{sid}-1234500")


def test_world_names_a_session_once_and_is_searchable(tmp_path):
    from lcsay.history_store import HistoryStore

    store = HistoryStore(tmp_path)
    sid = store.new_session()
    store.add_line(sid, "speaker", "hi")
    store.set_world(sid, "Black Cat")
    store.set_world(sid, "Second World")
    assert store.session(sid)["world"] == "Black Cat"
    assert [s["id"] for s in store.sessions(search="black cat")] == [sid]
    store.close()


def test_prune_unnamed_voices(tmp_path):
    import time

    from lcsay.history_store import DAY_S, HistoryStore
    store = HistoryStore(tmp_path / "h.db")
    store._run("INSERT INTO people(name,number,library,created) VALUES('',1,0,?)",
                     (time.time() - 40 * DAY_S,))
    store._run("INSERT INTO people(name,number,library,created) VALUES('',2,0,?)", (time.time(),))
    store._run("INSERT INTO people(name,number,library,created) VALUES('小明',3,1,?)",
               (time.time() - 99 * DAY_S,))
    assert store.prune_unnamed(0) == 0
    assert store.prune_unnamed(30) == 1
    assert sorted(p["number"] for p in store.people()) == [2, 3]


def test_session_list_can_skip_details_and_fill_them_later(store):
    """列表页先拿轻量汇总，只给摆出来的几场补人物和时间轴；补完要和一次取全一样。"""
    sid = store.new_session(1000.0)
    store.add_line(sid, "mic", "我说的话", ts=1001.0)
    store.add_line(sid, "speaker", "对方的话", ts=1005.0)
    full = store.sessions()

    light = store.sessions(detail=False)
    assert light[0]["lines"] == 2
    assert not {"shares", "voices", "sample"} & set(light[0])
    store.add_details(light)
    assert light == full
    assert light[0]["sample"] == ["我说的话", "对方的话"]


def test_session_world_is_the_one_with_most_lines(store):
    one, many = store.new_session(1000.0), store.new_session(5000.0)
    store.add_event(one, "world", "猫咖", 1000.0)
    store.add_event(one, "world", "猫咖", 1500.0)
    store.add_event(many, "world", "大厅", 5000.0)
    store.add_event(many, "world", "海边", 5100.0)
    store.add_line(many, "speaker", "a", ts=5010.0)
    store.add_line(many, "speaker", "b", ts=5200.0)
    store.add_line(many, "speaker", "c", ts=5201.0)

    found = {item["id"]: item for item in store.sessions()}
    assert (found[one]["world"], found[one]["worlds"]) == ("猫咖", 1)
    assert (found[many]["world"], found[many]["worlds"]) == ("海边", 2)
    assert [p["lines"] for p in store.world_segments_many([one, many])[many]] == [1, 2]


def test_history_database_uses_write_ahead_log(store):
    assert store._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_line_numbers_are_claimed_before_they_are_written(store):
    sid = store.new_session()
    first = store.add_line(sid, "mic", "一")
    held = store.claim_line()
    imported = store.import_session({"started": 1000.0}, [
        {"ts": 1000.0, "channel": "mic", "src": "导入"}], {})
    (other,) = store.lines(imported)
    assert held == first + 1 and other["id"] == first + 2       # 占着的号不会给别人
    assert store.add_line(sid, "mic", "二", line=held) == held
    outside = sqlite3.connect(store.path)                       # 另一个程序写了同一个库
    outside.execute("INSERT INTO lines(id, session, ts, channel, src) VALUES(?,?,1,'mic','外')",
                    (first + 3, sid))
    outside.commit()
    outside.close()
    assert store.add_line(sid, "mic", "三") == first + 4
    store.delete_session(sid)
    store.close()
    again = HistoryStore(store.root)
    assert again.claim_line() == first + 5                      # 删掉的号也不再用
    again.close()


def test_reading_sees_what_this_thread_is_still_writing(store):
    sid = store.new_session()
    with store._lock, store._db:
        store._db.execute("INSERT INTO people(name, number, library, created) VALUES('甲',1,0,1)")
        assert [person["name"] for person in store.people()] == ["甲"]
        assert store.sessions()[0]["id"] == sid
    assert [person["name"] for person in store.people()] == ["甲"]


def test_card_summary_follows_every_change(tmp_path):
    """卡片汇总有缓存：加句子、标人、改名、删句之后都得是新的，没动过的场不受影响。"""
    store = HistoryStore(tmp_path / "h")
    a, b = store.new_session(1000.0), store.new_session(2000.0)
    line = store.add_line(a, "speaker", "一", ts=1001.0, seconds=1.0)
    store.add_line(b, "mic", "二", ts=2001.0, seconds=1.0)

    def card(sid):
        return next(x for x in store.sessions() if x["id"] == sid)

    assert card(a)["shares"][0]["kind"] == "unknown" and len(card(b)["voices"]) == 1
    kept = store._details[b]
    store.add_line(a, "mic", "三", ts=1002.0, seconds=1.0)
    assert len(card(a)["voices"]) == 2 and card(a)["sample"] == ["一", "三"]
    assert store._details[b] is kept
    pid = store.new_person(a)
    store.show_person(pid)
    store.update_line(line, person=pid)
    assert ("person", pid) in card(a)["voices"][0][1]
    store.rename_person(pid, "阿月")
    assert "阿月" in {x["name"] for x in card(a)["shares"]}
    store.update_line(line, person=None, parts=[
        {"s": 0, "e": 1, "kind": "voice", "person": pid}, {"s": 1, "e": 2, "kind": "voice"}])
    assert card(a)["voices"][0][1] == [("person", pid), ("unknown", 0)]
    store.delete_session(b)
    assert [x["id"] for x in store.sessions()] == [a]
    store.add_line(a, "mic", "四", ts=1003.0, seconds=1.0)
    before = store.revision
    store.sessions()
    assert store.revision == before                 # 光看不算改动
    store.close()
