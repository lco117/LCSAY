"""VRChat 日志解析：进出、换世界、日志轮换、半行、重名、非 ASCII。"""

from __future__ import annotations

import os
import time

from lcsay.vrchat_log import STALE_S, LogTail, Room, RoomState, VRChatRoster


def line(body: str, tag: str = "[Behaviour] ", at: str = "20:00:00") -> str:
    return f"2026.12.07 {at} Debug      -  {tag}{body}"


def joined(name: str, uid: str = "") -> str:
    return line(f"OnPlayerJoined {name}" + (f" (usr_{uid})" if uid else ""))


def left(name: str, uid: str = "") -> str:
    return line(f"OnPlayerLeft {name}" + (f" (usr_{uid})" if uid else ""))


def write(path, *lines: str, mode: str = "a") -> None:
    with path.open(mode + "b") as handle:
        handle.write("".join(text + "\r\n" for text in lines).encode("utf-8"))


def test_join_leave_and_myself_is_excluded():
    state = RoomState()
    for text in (line("Entering Room: 猫咖"), line('Initialized PlayerAPI "我" is local'),
                 joined("我", "me"), joined("阿月", "a"), joined("Bob (alt)", "b"),
                 joined("carol"), line("OnPlayerLeftRoom")):
        state.feed(text)
    room = state.room()
    assert (room.world, room.players) == ("猫咖", ("Bob (alt)", "carol", "阿月"))
    state.feed(left("阿月", "a"))
    state.feed(left("carol"))
    assert state.room().players == ("Bob (alt)",)


def test_only_one_other_person_counts_from_a_moment_after_the_last_change():
    def at(clock: str) -> float:
        return time.mktime(time.strptime(f"2026.12.07 {clock}", "%Y.%m.%d %H:%M:%S"))

    state = RoomState()
    for text in (line("Entering Room: 猫咖"), joined("我", "me"), joined("阿月", "a")):
        state.feed(text)
    assert state.room().only(at("20:05:00")) == ""             # 还在加载
    state.feed(line('Initialized PlayerAPI "我" is local'))
    assert state.room().only(at("20:00:00")) == "" and state.room().only(at("20:00:02")) == "阿月"
    state.feed(line("OnPlayerJoined Bob (usr_b)", at="20:01:00"))
    assert state.room().only(at("20:05:00")) == ""             # 有第三个人
    state.feed(line("OnPlayerLeft Bob (usr_b)", at="20:02:00"))
    room = state.room()
    assert room.only(at("20:01:59")) == room.only(at("20:02:01")) == ""     # 可能是 Bob 走前说的
    assert room.only(at("20:02:02")) == "阿月"
    state.feed(line("OnPlayerLeft 阿月 (usr_a)", at="20:03:00"))
    assert state.room().only(at("20:05:00")) == ""             # 只剩我自己


def test_changing_world_and_quitting_clear_the_room():
    state = RoomState()
    state.feed(line("Entering Room: A"))
    state.feed(joined("x", "1"))
    state.feed(line("Entering Room: B"))
    assert state.room() == Room("B")
    state.feed(joined("y", "2"))
    state.feed(line("OnLeftRoom"))
    assert state.room() == Room()
    state.feed(line("Entering Room: C"))
    state.feed(line("VRCApplication: HandleApplicationQuit at 8258.9", tag=""))
    assert state.room() == Room()


def test_same_name_twice_stays_until_both_left():
    state = RoomState()
    state.feed(joined("双胞胎", "1"))
    state.feed(joined("双胞胎", "2"))
    state.feed(left("双胞胎", "1"))
    assert state.room().players == ("双胞胎",)


def test_text_that_only_contains_the_keywords_is_ignored():
    state = RoomState()
    state.feed(line("[Udon] chat: [Behaviour] OnPlayerJoined 假人", tag=""))
    state.feed("OnPlayerJoined 假人")
    assert state.room() == Room()


def test_tail_reads_half_lines_and_follows_a_new_file(tmp_path):
    old = tmp_path / "output_log_2026-12-07_10-00-00.txt"
    write(old, line("Entering Room: A"), joined("x", "1"))
    tail = LogTail(tmp_path)
    tail.poll()
    assert tail.room() == Room("A", ("x",))
    raw = (joined("半行名字", "2") + "\r\n").encode("utf-8")
    cut = raw.index("行".encode()) + 1                  # 切在一个汉字中间
    with old.open("ab") as handle:
        handle.write(raw[:cut])
    tail.poll()
    assert tail.room().players == ("x",)
    with old.open("ab") as handle:
        handle.write(raw[cut:])
    tail.poll()
    assert tail.room().players == ("x", "半行名字")
    write(tmp_path / "output_log_2026-12-07_11-00-00.txt", line("Entering Room: B"))
    tail.poll()
    assert tail.room() == Room("B")


def test_stale_or_missing_log_means_no_room(tmp_path):
    tail = LogTail(tmp_path, running=lambda: False)
    tail.poll()
    assert tail.room() == Room()
    path = tmp_path / "output_log_2026-12-07_10-00-00.txt"
    write(path, line("Entering Room: A"))
    past = time.time() - STALE_S - 60
    os.utime(path, (past, past))
    tail.poll()
    assert tail.room() == Room()
    playing = LogTail(tmp_path, running=lambda: True)       # 房间里很安静，日志好久没动，游戏还开着
    playing.poll()
    assert playing.room() == Room("A")


def test_roster_thread_follows_the_switch(tmp_path):
    write(tmp_path / "output_log_2026-12-07_10-00-00.txt", line("Entering Room: A"))
    on = [False]
    roster = VRChatRoster(lambda: on[0], folder=tmp_path)
    roster.sync()
    assert roster.room() == Room()
    on[0] = True
    roster.sync()
    deadline = time.monotonic() + 5
    while not roster.room().world and time.monotonic() < deadline:
        time.sleep(0.01)
    assert roster.room().world == "A"
    on[0] = False
    assert roster.room() == Room()
    roster.stop()
