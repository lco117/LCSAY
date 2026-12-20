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
