"""换世界与别人进出：日志事件、落库、开关、导出不带别人的名字。"""

from __future__ import annotations

import json
import time
import zipfile

from lcsay import history_io
from lcsay.history_store import HistoryStore
from lcsay.journal import Journal
from lcsay.settings import Settings
from lcsay.vrchat_log import Room, RoomState


def line(clock: str, body: str) -> str:
    return f"2026.12.08 {clock} Log        -  [Behaviour] {body}"


def test_people_already_there_are_not_joins_and_leaving_logs_nothing():
    state = RoomState()
    for text in (line("21:00:00", "Entering Room: 猫咖"),
                 line("21:00:20", "OnPlayerJoined 甲"),
                 line("21:00:20", "OnPlayerJoined 我"),
                 line("21:00:20", 'Initialized PlayerAPI "我" is local'),
                 line("21:00:22", "OnPlayerJoined 乙")):
        state.feed(text)
    room = state.room()
    assert room.present == 2 and room.arrived_at and not state.drain()
    state.feed(line("21:05:00", "OnPlayerJoined 丙"))
    state.feed(line("21:06:00", "OnPlayerLeft 甲"))
    assert [(kind, name) for _ts, kind, name in state.drain()] == [("join", "丙"), ("leave", "甲")]
    state.feed(line("21:07:00", "OnLeftRoom"))
    state.feed(line("21:07:00", "OnPlayerLeft 乙"))        # 自己退房时的那一串
    assert not state.drain()


def test_a_room_never_reached_is_not_arrived():
    state = RoomState()
    state.feed(line("21:00:00", "Entering Room: 半路取消"))
    assert state.room().arrived_at == 0


def journal(tmp_path, **flags) -> tuple[Journal, Settings]:
    settings = Settings(history_enabled=True, vrchat_roster_enabled=True, **flags)
    return Journal(lambda: settings, root=tmp_path), settings


def test_visits_are_recorded_and_the_busiest_world_names_the_session(tmp_path, monkeypatch):
    book, _settings = journal(tmp_path)
    now = time.time()
    room = [Room("猫咖", arrived_at=now - 100, present=3)]
    monkeypatch.setattr(book.roster, "room", lambda: room[0])
    book.line("mic", "一")
    book._on_room(room[0], [(now, "join", "丙")])            # 进出开关默认关
    room[0] = Room("屋顶", arrived_at=time.time() + 0.01, present=5)
    book._on_room(room[0], [])
    time.sleep(0.05)
    book.line("mic", "二")
    book.line("mic", "三")
    sid = book.session
    assert [e["kind"] for e in book.store.events(sid)] == ["world", "world"]
    parts = book.store.world_segments(sid)
    seen = [(p["world"], p["lines"], p["people"]) for p in parts]
    assert seen == [("猫咖", 1, 3), ("屋顶", 2, 5)]
    session = book.store.session(sid)
    assert session["world"] == "屋顶" and session["worlds"] == 2
    assert book.store.sessions(search="猫咖")
    book.close()


def test_joins_are_kept_only_with_the_switch_and_never_exported(tmp_path, monkeypatch):
    book, _settings = journal(tmp_path / "a", vrchat_events_enabled=True)
    room = Room("猫咖", arrived_at=time.time() - 60, present=1)
    monkeypatch.setattr(book.roster, "room", lambda: room)
    book.line("mic", "一")
    book._on_room(room, [(time.time() - 3600, "join", "开场前"), (time.time() + 1, "join", "丙")])
    sid = book.session
    assert [e["name"] for e in book.store.events(sid)] == ["猫咖", "丙"]

    target = tmp_path / "out.lcsay.zip"
    history_io.export_sessions(book.store, [sid], target, with_audio=False)
    with zipfile.ZipFile(target) as pack:
        text = "".join(pack.read(n).decode("utf-8") for n in pack.namelist())
    assert "丙" not in text and json.dumps("猫咖", ensure_ascii=False) in text

    other = HistoryStore(tmp_path / "b")
    result = history_io.import_package(other, target)
    assert [(e["kind"], e["name"]) for e in other.events(result.imported[0])] == [("world", "猫咖")]
    other.delete_session(result.imported[0])
    assert not other.events(result.imported[0])
    other.close()
    book.close()
