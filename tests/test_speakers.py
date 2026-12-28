"""分人规则与手动标记：用可控的二维「声纹」代替模型。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from lcsay import speakers
from lcsay.history_store import RATE, HistoryStore
from lcsay.speakers import NEW_PERSON, SpeakerBook, encode_vec
from lcsay.voiceprint import STATUS_MULTI, STATUS_SHORT, Analysis, runs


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


CLIP = np.full(3 * 16000, .1, np.float32)


def _know(book, sid, name, voice, times=2):
    """同一个声音、几句都对上他的名牌：样本才收得进来。返回这几句。"""
    lines = []
    for _ in range(times):
        lines.append(_hear(book, sid, voice))
        book.tag(lines[-1], name, True, CLIP, {name})
    return lines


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


def test_a_voice_is_learned_once_two_tagged_lines_sound_alike(tmp_path, monkeypatch):
    book, store, sid = _tag_book(tmp_path)
    monkeypatch.setitem(speakers._tier, "named_only", True)          # 只要有名字的声音
    line = _hear(book, sid, [0, 1])
    book.tag(line, "Bobby", True, CLIP)                             # 牌子亮着的未必就是他在说
    assert _name(book, line) == "Bobby" and store.prints() == []
    early = _hear(book, sid, [0, 1])
    assert _name(book, early) == ""
    again = _hear(book, sid, [0.1, 0.995])
    assert set(book.tag(again, "Bobby", True, CLIP)) == {again, early}      # 收下，前面没标的补上
    assert [row["line"] for row in store.prints()] == [again] and _name(book, early) == "Bobby"
    assert store.line(_hear(book, sid, [0, 1]))["person"] == store.line(line)["person"]
    other = _hear(book, sid, [1, 0])                                # 完全不像：名字照记，声音不收
    book.tag(other, "Bobby", True, CLIP)
    assert all(row["line"] != other for row in store.prints(store.line(line)["person"]))


def test_the_only_other_person_in_the_room_gets_the_line_but_no_sample(tmp_path, monkeypatch):
    book, store, sid = _tag_book(tmp_path)
    monkeypatch.setitem(speakers._tier, "named_only", True)
    lines = [_hear(book, sid, [0, 1]) for _ in range(3)]
    lines.append(store.add_line(sid, "speaker", "嗯"))
    store.update_line(lines[-1], status=STATUS_SHORT)
    for line in lines:
        assert book.only(line, "Bobby") == [line] and _name(book, line) == "Bobby"
    assert {store.line(line)["how"] for line in lines} == {"room"} and store.prints() == []
    assert _name(book, _hear(book, sid, [0, 1])) == ""  # 房间里又有了别人：单凭声音还不认得
    book.tag(lines[0], "Carol", True, CLIP)                        # 名牌看清了才算数
    assert book.only(lines[0], "Bobby") == [] and _name(book, lines[0]) == "Carol"
    book.assign(lines[1], None, enrich=False)                       # 你自己取消的，不再标上
    assert book.only(lines[1], "Bobby") == [] and _name(book, lines[1]) == ""


def test_long_sentences_in_a_room_for_two_become_samples(tmp_path, monkeypatch):
    book, store, sid = _tag_book(tmp_path)
    monkeypatch.setitem(speakers._tier, "named_only", True)

    def said(vec, seconds):
        line = _hear(book, sid, vec)
        store.update_line(line, seconds=seconds)
        book.only(line, "Bobby", CLIP)
        return line

    said([0, 1], 2.0)
    said([0, 1], 6.0)                                               # 头一句长的先等等
    assert store.prints() == []
    said([1, 0], 6.0)                                               # 视频里的声音：没有第二句像它
    assert store.prints() == []
    kept = said([0.05, 0.999], 6.0)
    assert [row["line"] for row in store.prints()] == [kept]
    said([1, 0], 9.0)                                               # 和他的样本不是一个声音
    said([0, 1], 1.0)                                               # 太短
    assert [row["line"] for row in store.prints()] == [kept]


def test_a_video_in_a_room_for_two_is_taken_back_once_his_voice_is_known(tmp_path, monkeypatch):
    book, store, sid = _tag_book(tmp_path)
    monkeypatch.setitem(speakers._tier, "named_only", True)
    video, his = _hear(book, sid, [1, 0]), _hear(book, sid, [0.05, 0.999])
    assert book.only(video, "Bobby") and book.only(his, "Bobby")
    _know(book, sid, "Bobby", [0, 1], times=4)                     # 三条样本：声音熟了
    assert len(store.prints()) >= speakers.SOLID_PRINTS
    assert _name(book, video) == "" and _name(book, his) == "Bobby"
    assert book.only(_hear(book, sid, [1, 0]), "Bobby") == []       # 以后完全不像的也不标


def test_a_new_voice_does_not_take_lines_named_by_the_room(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    lines = []
    for _ in range(4):                                              # 攒够三句会编成「声音 1」
        lines.append(_hear(book, sid, [0, 1]))
        book.only(lines[-1], "Bobby")
    assert {_name(book, line) for line in lines} == {"Bobby"}
    bobby = store.line(lines[0])["person"]
    assert all(row["person"] != bobby for row in store.prints())     # 样本不归他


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
    first, second = _know(book, sid, "Alice", [1, 0])
    alice = store.line(first)["person"]
    lines = [_hear(book, sid, [1, 0]) for _ in range(4)]
    assert [book.tag(line, "Bobby", True) for line in lines[:3]] == [[], [], []]
    assert {store.line(line)["person"] for line in lines} == {alice}
    assert set(book.tag(lines[3], "Bobby", True)) == {first, second, *lines}    # 当初认错了
    bobby = store.line(lines[3])["person"]
    assert store.person(bobby)["name"] == "Bobby"
    assert {row["person"] for row in store.prints()} == {bobby}
    assert store.line(first)["person"] == bobby                     # 最早认错的那句也跟着改


def test_every_agreement_makes_a_name_harder_to_take_away(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    alice = store.line(_know(book, sid, "Alice", [1, 0])[0])["person"]
    book.tag(_hear(book, sid, [1, 0]), "Bobby", True, lit={"Alice", "Bobby"})   # 她的牌子也亮着
    for _ in range(5):
        assert book.tag(_hear(book, sid, [1, 0]), "Bobby", True) == []
    assert {row["person"] for row in store.prints()} == {alice}


def test_voice_and_tag_are_weighed_together(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    for name, voice in (("Alice", [1, 0]), ("Bobby", [0, 1])):
        _know(book, sid, name, voice)
    line, alices = store.add_line(sid, "speaker", "嗯", seconds=1.0), vec(20)
    both = {"Alice", "Bobby"}
    assert book.judge(line, "Bobby", both, alices) == "Alice"               # 都亮着：听声音的
    assert book.judge(line, "", {"Alice"}, alices) == "Alice"               # 名牌拿不准，声音定
    assert book.judge(line, "Bobby", {"Bobby"}, alices) == ""               # 像的人没亮：不标
    assert book.judge(line, "Carol", {"Carol"}, vec(225)) == "Carol"        # 谁都不像：听名牌的
    assert book.judge(line, "Bobby", {"Bobby"}, None) == "Bobby"            # 没有声纹


def test_a_voice_unlike_his_never_gets_his_name(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    _know(book, sid, "Bobby", [0, 1])
    line = store.add_line(sid, "speaker", "嗯", seconds=1.0)
    assert {book.judge(line, "Bobby", {"Bobby"}, vec(180)) for _ in range(20)} == {""}
    # 从头到尾只亮着他一块牌子：样本还少时听名牌的，早就熟了的不听
    assert book.judge(line, "Bobby", {"Bobby"}, vec(180), alone=True) == "Bobby"
    _know(book, sid, "Bobby", [0, 1])
    assert len(store.prints()) == 3
    assert book.judge(line, "Bobby", {"Bobby"}, vec(180), alone=True) == ""
    assert book.judge(line, "Bobby", {"Bobby"}, vec(80), alone=True) == "Bobby"


def test_coincidences_in_a_long_chat_do_not_add_up(tmp_path):
    """聊得久了，总会零星撞上几次身后的 Bobby 亮着：认得的声音不改名，没名字的也不归他。"""
    book, store, sid = _tag_book(tmp_path)
    alices, strangers = _know(book, sid, "Alice", [1, 0]), []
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


def _name(book, line):
    person = book.store.line(line)["person"]
    return book.store.person(person)["name"] if person else ""


def _mixed_up(book, sid, hers, his):
    """他说话时亮着她的名牌，声音被收成她的（旧版会这样）；下一句就认成了她。"""
    for voice in (hers, hers, hers, his):
        line = _hear(book, sid, voice)
        book.tag(line, "Alice", True, CLIP, {"Alice"})
    alice = book.store.person_by_vrc("Alice")["id"]
    assert len(book.store.prints(alice)) == 2                       # 现在不像的先不收
    book.add_print(alice, np.array(his, np.float32), CLIP, source="auto", session=sid, line=line)
    return line, _hear(book, sid, his)


def test_a_voice_learned_under_the_wrong_name_goes_back_to_its_owner(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    alices, bobbys = [1, 0, 0], [0.3, 0.95, 0]
    line, wrong = _mixed_up(book, sid, alices, bobbys)
    assert _name(book, line) == _name(book, wrong) == "Alice"
    mine = [_hear(book, sid, bobbys) for _ in range(3)]
    for said in mine:
        book.tag(said, "Bobby", True, CLIP, {"Bobby"}, alone=True)
    assert [_name(book, said) for said in (*mine, line, wrong)] == ["Bobby"] * 5
    alice = store.person_by_vrc("Alice")["id"]
    assert len(store.prints(alice)) == 2                            # 她自己的两条还在
    # 混进她那里的那条扔掉了；他的样本从对上两次名牌的那句收起
    assert {row["line"] for row in store.prints() if row["person"] != alice} == {*mine[1:]}
    assert _name(book, _hear(book, sid, bobbys)) == "Bobby"
    assert _name(book, _hear(book, sid, alices)) == "Alice"


def test_marking_one_line_pulls_the_same_voice_out_of_someone_else(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    line, later = _mixed_up(book, sid, [1, 0], [0.3, 0.95])
    alice = store.person_by_vrc("Alice")["id"]
    store.save_audio(later, CLIP)
    done = book.assign(later, NEW_PERSON, models=FakeModels(np.array([0.3, 0.95], np.float32)))
    assert store.line(line)["person"] == done.person and len(store.prints(alice)) == 2
    assert book.undo(done, models=FakeModels())
    assert store.line(line)["person"] == alice
    assert line in {row["line"] for row in store.prints(alice)}


def test_a_different_voice_is_not_learned_at_once(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    _know(book, sid, "Alice", [1, 0, 0])
    alice = store.person_by_vrc("Alice")["id"]
    for count in (1, 1, 4):                                         # 对上三次才信她还有这种声音
        book.tag(_hear(book, sid, [0, 1, 0]), "Alice", True, CLIP)
        assert len(store.prints(alice)) == count


def test_a_new_name_does_not_start_from_someone_elses_voice(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    _know(book, sid, "Alice", [1, 0])
    line = _hear(book, sid, [0.5, 0.866])                           # 有点像 Alice，又认不准
    book.tag(line, "Bobby", True, CLIP)
    assert _name(book, line) == "Bobby" and store.prints(store.line(line)["person"]) == []


def test_one_wrong_tag_does_not_give_a_whole_new_voice_away(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    _know(book, sid, "Alice", [1, 0])
    book.tag(_hear(book, sid, [0, 1]), "Alice", True, CLIP)         # 别人在说，亮着的是 Alice
    others = [_hear(book, sid, [0, 1]) for _ in range(2)]           # 攒够三句：是个新的声音
    assert {_name(book, line) for line in others} == {""}
    assert store.line(others[0])["person"] and len(store.prints(1)) == 1


def test_the_only_lit_tag_beats_the_voice_unless_it_is_well_proven(tmp_path):
    book, _store, sid = _tag_book(tmp_path)
    _know(book, sid, "Alice", [1, 0])
    first = _hear(book, sid, [1, 0])
    assert _name(book, first) == "Alice"
    assert book.tag(first, "Bobby", True, CLIP, {"Bobby"}) == []            # 还亮着别人：听声音的
    assert first in book.tag(first, "Bobby", True, CLIP, {"Bobby"}, alone=True)
    assert _name(book, first) == "Bobby"

    other, _store, sid = _tag_book(tmp_path / "proven")
    for _ in range(3):
        other.tag(_hear(other, sid, [1, 0]), "Alice", True, CLIP)
    behind = _hear(other, sid, [1, 0])                      # 她走近了，身后 Bobby 亮着
    assert other.tag(behind, "Bobby", True, CLIP, {"Bobby"}, alone=True) == []
    assert _name(other, behind) == "Alice"


def test_a_name_guessed_from_the_voice_is_no_proof(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    line = _hear(book, sid, [1, 0])
    book.tag(line, "Alice", False, CLIP)
    assert store.line(line)["vec"] is None and store.prints() == []


def test_only_named_voices(tmp_path):
    book, store, sid = _tag_book(tmp_path)
    old = [_hear(book, sid, [1, 0, 0]) for _ in range(3)]
    assert _name(book, old[0]) == "" and store.line(old[0])["person"]       # 以前攒下的「声音 1」
    speakers.configure("safe", 1, named_only=True)
    try:
        assert store.line(_hear(book, sid, [1, 0, 0]))["person"] is None    # 不拿来比
        for _ in range(4):
            assert store.line(_hear(book, sid, [0, 1, 0]))["person"] is None
        assert len(store.people()) == 1                                     # 也不再编号
        _know(book, sid, "Bobby", [0, 1, 0])
        assert _name(book, _hear(book, sid, [0, 1, 0])) == "Bobby"          # 看到名牌的才认
    finally:
        speakers.configure("safe", 3)


def test_only_clean_lines_become_samples(tmp_path):
    """混着别人声音的、单凭声音认出来而名牌没证实过的，都不收成样本。"""
    from lcsay.voiceprint import Analysis

    book, store, sid = _tag_book(tmp_path)
    alice = store.line(_know(book, sid, "Alice", [1, 0])[0])["person"]
    assert len(store.prints(alice)) == 1
    mixed = store.add_line(sid, "speaker", "旁边有人插话", seconds=3.0)
    book.observe(mixed, Analysis(3.0, "", vec(0), clean=False), CLIP)
    assert _name(book, mixed) == "Alice" and len(store.prints(alice)) == 1
    _hear(book, sid, [1, 0])                                        # 名牌证实过两次的声音：收
    assert len(store.prints(alice)) == 2
    near = _hear(book, sid, [0.62, 0.785])                          # 勉强够像：标上，不收
    assert _name(book, near) == "Alice" and len(store.prints(alice)) == 2
    # 名牌认的是 Bobby、她的牌子只是也亮着：还标她，不收。名牌认的也是她才收
    book.tag(near, "Bobby", True, CLIP, {"Alice", "Bobby"})
    assert _name(book, near) == "Alice" and len(store.prints(alice)) == 2
    book.tag(_hear(book, sid, [0.62, 0.785]), "Alice", True, CLIP, {"Alice"})
    assert len(store.prints(alice)) == 3


def test_a_wrong_sample_is_thrown_out_with_the_lines_it_caused(tmp_path):
    """以前收错的一条，会让另一个人一直被认成她：扔掉那条，因它认出来的句子不再标。"""
    book, store, sid = _tag_book(tmp_path)
    line, wrong = _mixed_up(book, sid, [1, 0], [0.3, 0.95])
    alice = store.person_by_vrc("Alice")["id"]
    assert _name(book, wrong) == "Alice" and len(store.prints(alice)) == 3
    moves = book.settle()
    assert [(move[0], move[2]) for move in moves.lines] == [(wrong, None)]
    left = {row["line"] for row in store.prints(alice)}
    assert line not in left and len(left) == 2
    row = store.line(wrong)
    assert (row["person"], row["how"], row["status"]) == (None, "", speakers.STATUS_UNSURE)
    assert _name(book, _hear(book, sid, [0.3, 0.95])) == ""         # 不再一错再错
    assert book.settle().lines == []


def test_short_lines_follow_when_the_voice_changes_hands(tmp_path):
    """短句只凭声音认：当初认错了人，后来改正时短句也要跟着改，但短句不能拿来当证据。"""
    from lcsay.voiceprint import STATUS_SHORT, Analysis

    book, store, sid = _tag_book(tmp_path)
    _know(book, sid, "Alice", [1, 0])
    short = store.add_line(sid, "speaker", "嗯好", seconds=1.0)
    assert book.observe(short, Analysis(1.0, STATUS_SHORT, vec(0)), CLIP) == [short]
    assert _name(book, short) == "Alice" and store.line(short)["vec"] is not None
    for said in [_hear(book, sid, [1, 0]) for _ in range(4)]:
        changed = book.tag(said, "Bobby", True)
    assert short in changed and _name(book, short) == "Bobby"
    alone = store.add_line(sid, "speaker", "哦", seconds=1.0)
    book.observe(alone, Analysis(1.0, STATUS_SHORT, vec(90)), CLIP)
    book.tag(alone, "Carol", True)
    assert _name(book, alone) == "Carol" and not book._proofs().near(vec(90))


def test_someone_who_only_says_uh_huh_is_not_a_second_speaker():
    def part(person, seconds):
        return {"person": person, "seconds": seconds}

    assert speakers.talkers([part(1, 4.0), part(2, 0.8), part(None, 3.0), part(1, 1.0)]) == [1]
    assert speakers.talkers([part(1, 4.0), part(2, 2.0)]) == [1, 2]
    assert speakers.talkers([part(1, 1.0), part(2, 0.8)]) == [1, 2]
    assert speakers.talkers([{"person": 3}, {"person": 4}]) == [3, 4]       # 没记时长的老记录


def test_a_line_with_an_uh_huh_is_matched_but_never_learned(book):
    sid = book.store.new_session()
    pid = book.store.line([say(book, sid, 0)[0] for _ in range(2)][-1])["person"]
    prints = len(book.store.prints(pid))
    line = book.store.add_line(sid, "speaker", "x", seconds=4.0)
    assert book.observe(line, Analysis(4.0, "", vec(0), aside=True), AUDIO) == [line]
    assert book.store.line(line)["person"] == pid and len(book.store.prints(pid)) == prints
    for _ in range(4):                          # 没见过的声音，每句都有人插话：也不攒成新的人
        line = book.store.add_line(sid, "speaker", "x", seconds=4.0)
        assert book.observe(line, Analysis(4.0, "", vec(120), aside=True), AUDIO) == []
    assert [person["id"] for person in book.store.people()] == [pid]
