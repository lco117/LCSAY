"""分人规则与手动标记：用可控的二维「声纹」代替模型。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from lcsay import speakers
from lcsay.history_store import RATE, HistoryStore
from lcsay.speakers import NEW_PERSON, SpeakerBook, encode_vec
from lcsay.voiceprint import STATUS_MULTI, Analysis, runs


def vec(degrees: float) -> np.ndarray:
    a = math.radians(degrees)
    return np.array([math.cos(a), math.sin(a)], np.float32)


AUDIO = np.full(4 * RATE, 0.1, np.float32)


class FakeModels:
    def __init__(self, voice=None, crowd=(0.0, 0.0)):
        self.vec, self.crowd = vec(0) if voice is None else voice, crowd

    def voiced(self, x):
        return x

    def crowding(self, x):
        return self.crowd

    def embed(self, x):
        return self.vec


@pytest.fixture()
def book(tmp_path):
    speakers.configure("safe", 2)          # 默认是攒够 3 句才编号；这里按 2 句，用例里的剧情更短
    speakers._PILES.clear()
    store = HistoryStore(tmp_path / "history")
    yield SpeakerBook(store)
    store.close()
    speakers.configure("safe", 3)
    speakers._PILES.clear()


def say(book, sid, degrees, seconds=3.0, status=""):
    line = book.store.add_line(sid, "speaker", f"line {degrees}", seconds=seconds)
    book.store.save_audio(line, AUDIO[:int(seconds * RATE)])
    analysis = Analysis(seconds, status, None if status else vec(degrees))
    return line, book.observe(line, analysis, AUDIO)


def test_voice_is_shown_only_from_its_second_line(book):
    sid = book.store.new_session()
    first, changed = say(book, sid, 0)
    assert changed == []
    second, changed = say(book, sid, 5)
    assert changed == [first, second]
    pid = book.store.line(second)["person"]
    assert book.store.person(pid)["number"] == 1


def test_unsure_and_multi_lines_get_no_label(book):
    sid = book.store.new_session()
    say(book, sid, 0)
    say(book, sid, 0)
    unsure, _ = say(book, sid, 65)             # cos 0.42：不够像，也不够不像
    multi, _ = say(book, sid, 0, status=STATUS_MULTI)
    assert book.store.line(unsure)["person"] is None
    assert book.store.line(unsure)["status"] == "unsure"
    assert book.store.line(multi)["person"] is None


def test_enough_talk_joins_library_and_is_known_next_session(book):
    sid = book.store.new_session()
    for _ in range(4):
        line, _ = say(book, sid, 0, seconds=4.0)
    pid = book.store.line(line)["person"]
    assert book.store.person(pid)["library"] == 1
    later = book.store.new_session()
    line, changed = say(book, later, 3)
    assert changed == [line] and book.store.line(line)["person"] == pid


def test_split_pieces_match_but_never_add_prints(book):
    sid = book.store.new_session()
    say(book, sid, 0)
    line, _ = say(book, sid, 0)
    pid = book.store.line(line)["person"]
    before = len(book.store.prints(pid))
    parts = [{"s": 0, "e": RATE * 2, "kind": "voice", "person": None, "how": "",
              "vec": encode_vec(vec(8))},
             {"s": RATE * 2, "e": RATE * 3, "kind": "overlap", "person": None, "how": "",
              "vec": ""}]
    assert book.match_parts(sid, parts) == 1
    assert parts[0]["person"] == pid and parts[1]["person"] is None
    assert len(book.store.prints(pid)) == before


def test_manual_mark_enriches_backfills_and_can_be_undone(book):
    sid = book.store.new_session()
    say(book, sid, 0)
    line, _ = say(book, sid, 0)
    pid = book.store.line(line)["person"]
    unsure, _ = say(book, sid, 62)
    other, _ = say(book, sid, 65)
    result = book.assign(unsure, pid, models=FakeModels(vec(62)))
    assert result.enriched and result.backfilled >= 1
    assert book.store.line(other)["person"] == pid
    assert book.store.line(unsure)["how"] == "manual"
    assert any(r["source"] == "manual" for r in book.store.prints(pid))
    book.assign(unsure, None, models=FakeModels())
    assert book.store.line(unsure)["person"] is None
    assert not any(r["source"] == "manual" for r in book.store.prints(pid))
    assert book.store.line(other)["person"] == pid, "回填过的不跟着撤"


def test_manual_mark_refuses_to_enrich_crowded_or_short_audio(book):
    sid = book.store.new_session()
    line, _ = say(book, sid, 0, status=STATUS_MULTI)
    parts = [{"s": 0, "e": RATE, "kind": "voice", "person": None, "how": "", "vec": "",
              "text": ""}]
    book.store.update_line(line, parts=parts)
    short = book.assign(line, NEW_PERSON, part=0, models=FakeModels())
    assert short.why == "short" and not short.enriched
    assert book.store.line(line)["parts"][0]["person"] == short.person
    parts = book.store.line(line)["parts"]
    parts[0]["e"] = 3 * RATE
    book.store.update_line(line, parts=parts)
    crowded = book.assign(line, short.person, part=0, models=FakeModels(crowd=(0.5, 0.5)))
    assert crowded.why == "multi"
    assert book.store.prints(short.person) == []


def test_undo_restores_label_voiceprints_and_library(book):
    sid = book.store.new_session()
    say(book, sid, 0)
    line, _ = say(book, sid, 0)
    first = book.store.line(line)["person"]
    other = book.store.new_person(sid)
    prints = len(book.store.prints(first))
    done = book.assign(line, other, models=FakeModels(vec(0)))
    assert done.enriched and done.dropped == 1 and book.store.person(other)["library"]
    assert book.undo(done, models=FakeModels(vec(0)))
    row = book.store.line(line)
    assert (row["person"], row["how"]) == (first, "auto")
    assert book.store.prints(other) == [] and not book.store.person(other)["library"]
    assert len(book.store.prints(first)) == prints, "原来那个人的声纹补回来"
    again = book.assign(line, other, models=FakeModels(vec(0)))
    book.assign(line, None, models=FakeModels())
    assert not book.undo(again), "后面又改过就不动"


def test_mic_lines_cannot_be_assigned(book):
    sid = book.store.new_session()
    line = book.store.add_line(sid, "mic", "我")
    assert book.assign(line, NEW_PERSON, models=FakeModels()).person is None
    assert book.store.people() == []


def test_runs_break_on_speaker_change_and_overlap():
    classes = np.array([1] * 80 + [2] * 80 + [4] * 40 + [0] * 40 + [1] * 80)
    at = np.arange(len(classes)) * 270 + 495
    kinds = [kind for _s, _e, kind in runs(classes, at, 160000)]
    assert kinds == ["voice", "voice", "overlap", "voice"]


# ---------- 名牌和声纹合在一起 ----------
def _tag_book(tmp_path):
    from lcsay import speakers as module
    from lcsay.history_store import HistoryStore

    module.forget_piles()
    module._VOTES.clear()
    module.configure("safe", 3)
    module.set_presence(lambda: None)
    store = HistoryStore(tmp_path / "tags")
    return module.SpeakerBook(store), store, store.new_session()


def _hear(book, sid, vec, text="话"):
    from lcsay.voiceprint import Analysis

    line = book.store.add_line(sid, "speaker", text, seconds=3.0)
    book.observe(line, Analysis(3.0, "", np.array(vec, np.float32)),
                 np.full(3 * 16000, .1, np.float32))
    return line


def test_a_name_tag_alone_is_kept_in_the_history(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    first, second = (store.add_line(sid, "speaker", text) for text in ("嗯", "好"))
    assert book.tag(first, "Alice", True) == [first] and book.tag(second, "Alice", True) == [second]
    rows = [store.line(line) for line in (first, second)]
    assert rows[0]["person"] == rows[1]["person"] and {r["how"] for r in rows} == {"tag"}
    person = store.person(rows[0]["person"])
    assert (person["name"], person["vrc"], person["library"]) == ("Alice", "Alice", 0)
    assert person["number"] > 0


def test_a_voice_gets_the_name_after_two_matches(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    lines = [_hear(book, sid, [1, 0]) for _ in range(4)]            # 攒够三句：「声音 1」
    voice = store.line(lines[0])["person"]
    assert voice and not store.person(voice)["name"]
    book.tag(lines[2], "Alice", True)
    assert store.line(lines[0])["person"] == voice                  # 只对上一次，还不算数
    assert set(book.tag(lines[3], "Alice", True)) == set(lines)
    alice = store.line(lines[0])["person"]
    assert store.person(alice)["name"] == "Alice" and store.person(voice) is None
    later = _hear(book, sid, [1, 0])
    assert store.line(later)["person"] == alice                     # 以后光凭声音就认得


def test_a_tagged_line_teaches_the_voice(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    audio = np.full(3 * 16000, .1, np.float32)
    line = _hear(book, sid, [0, 1])
    book.tag(line, "Bobby", True, audio)
    assert len(store.prints(store.line(line)["person"])) == 1
    assert store.line(_hear(book, sid, [0, 1]))["person"] == store.line(line)["person"]
    other = _hear(book, sid, [1, 0])                                # 完全不像：名字照记，声音不收
    book.tag(other, "Bobby", True, audio)
    assert all(row["line"] != other for row in store.prints(store.line(line)["person"]))


def test_a_name_known_only_from_the_voice_proves_nothing(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    lines = [_hear(book, sid, [1, 0]) for _ in range(5)]
    voice = store.line(lines[0])["person"]
    for line in lines[2:]:
        book.tag(line, "Alice", False)
    assert store.line(lines[0])["person"] == voice


def test_what_the_user_said_wins_over_the_name_tag(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    lines = [_hear(book, sid, [1, 0]) for _ in range(4)]
    voice = store.line(lines[0])["person"]
    store.rename_person(voice, "老王")
    book.assign(lines[0], voice, enrich=False)
    assert book.tag(lines[0], "Alice", True) == [] == book.tag(lines[3], "Alice", True)
    assert store.line(lines[3])["person"] == voice and store.person(voice)["name"] == "老王"


def test_a_known_voice_stands_until_the_tags_disagree_again_and_again(tmp_path):
    """说话的人离得近，自己的名牌在画面外，亮着的是身后的人：一两句不算数。"""
    book, store, sid = _tag_book(tmp_path)
    first = _hear(book, sid, [1, 0])
    book.tag(first, "Alice", True, np.full(3 * 16000, .1, np.float32))
    alice = store.line(first)["person"]
    lines = [_hear(book, sid, [1, 0]) for _ in range(3)]
    assert [book.tag(line, "Bobby", True) for line in lines[:2]] == [[], []]
    assert {store.line(line)["person"] for line in lines} == {alice}
    assert set(book.tag(lines[2], "Bobby", True)) == set(lines)     # 当初认错了：声音还给 Bobby
    bobby = store.line(lines[2])["person"]
    assert store.person(bobby)["name"] == "Bobby"
    assert {row["person"] for row in store.prints()} == {bobby}
    assert store.line(first)["person"] == alice                     # 名牌上看到过的那句不动


def test_every_agreement_makes_a_name_harder_to_take_away(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    first = _hear(book, sid, [1, 0])
    book.tag(first, "Alice", True, np.full(3 * 16000, .1, np.float32))
    alice = store.line(first)["person"]
    book.tag(_hear(book, sid, [1, 0]), "Alice", True)
    book.tag(_hear(book, sid, [1, 0]), "Bobby", True, lit={"Alice", "Bobby"})   # 她的牌子也亮着
    for _ in range(5):
        assert book.tag(_hear(book, sid, [1, 0]), "Bobby", True) == []
    assert {row["person"] for row in store.prints()} == {alice}


def test_voice_and_tag_are_weighed_together(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    audio = np.full(3 * 16000, .1, np.float32)
    for name, voice in (("Alice", [1, 0]), ("Bobby", [0, 1])):
        book.tag(_hear(book, sid, voice), name, True, audio)
    line, alices = store.add_line(sid, "speaker", "嗯", seconds=1.0), vec(20)
    both = {"Alice", "Bobby"}
    assert book.judge(line, "Bobby", both, alices) == "Alice"               # 都亮着：听声音的
    assert book.judge(line, "", {"Alice"}, alices) == "Alice"               # 名牌拿不准，声音定
    assert book.judge(line, "Bobby", {"Bobby"}, alices) == ""               # 像的人没亮：不标
    assert book.judge(line, "Carol", {"Carol"}, vec(225)) == "Carol"        # 谁都不像：听名牌的
    assert book.judge(line, "Bobby", {"Bobby"}, None) == "Bobby"            # 没有声纹


def test_a_voice_unlike_his_never_gets_his_name(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    book.tag(_hear(book, sid, [0, 1]), "Bobby", True, np.full(3 * 16000, .1, np.float32))
    line = store.add_line(sid, "speaker", "嗯", seconds=1.0)
    assert {book.judge(line, "Bobby", {"Bobby"}, vec(180)) for _ in range(20)} == {""}


def test_coincidences_in_a_long_chat_do_not_add_up(tmp_path):
    """聊得久了，总会零星撞上几次身后的 Bobby 亮着：认得的声音不改名，没名字的也不归他。"""
    book, store, sid = _tag_book(tmp_path)
    first = _hear(book, sid, [1, 0])
    book.tag(first, "Alice", True, np.full(3 * 16000, .1, np.float32))
    alices, strangers = [first], []
    for turn in range(40):
        for said, voice in ((alices, [1, 0]), (strangers, [0, 1])):
            said.append(_hear(book, sid, voice))
            if turn % 5 == 4:
                book.tag(said[-1], "Bobby", True)
    names = [[store.person(store.line(line)["person"])["name"] for line in said]
             for said in (alices, strangers)]
    assert set(names[0]) == {"Alice"}
    assert (names[1].count(""), names[1].count("Bobby")) == (32, 8)     # 只有撞上的那几句


def test_lines_with_several_people_are_not_given_to_one(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    line = store.add_line(sid, "speaker", "一起说")
    store.update_line(line, status=STATUS_MULTI)
    assert book.tag(line, "Alice", True) == [] and store.line(line)["person"] is None
