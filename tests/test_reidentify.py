"""重新识别一整场：手动的不动、只认认定过的人、可撤销。"""

from __future__ import annotations

import numpy as np

from lcsay.history_store import RATE, HistoryStore
from lcsay.reidentify import reidentify, undo
from lcsay.speakers import SpeakerBook
from lcsay.voiceprint import Analysis


def vec(*v):
    a = np.array(v, np.float32)
    return a / np.linalg.norm(a)


KNOWN, OTHER, BLURRY = vec(1, 0, 0), vec(0, 1, 0), vec(0.42, 0.9, 0)


def setup(tmp_path):
    """阿月（起过名）有一份别场的声纹；本场有个认错来的「声音 N」占着别人的话。"""
    store = HistoryStore(tmp_path / "history")
    sid = store.new_session()
    named = store.new_person("")
    store.rename_person(named, "阿月")
    store.add_print(named, KNOWN, source="manual", session="old")
    stale = store.new_person(sid)
    store.show_person(stale)
    store.add_print(stale, OTHER, source="auto", session=sid)
    lines = {}
    for name, v, person, how in (("hers", KNOWN, stale, "auto"), ("stranger", OTHER, stale, "auto"),
                                 ("blurry", BLURRY, named, "auto"), ("hand", OTHER, named, "manual")):
        line = store.add_line(sid, "speaker", name, seconds=3)
        store.update_line(line, person=person, how=how, vec=v.tobytes())
        lines[name] = line
    return store, sid, named, stale, lines


def people_of(store, lines):
    return {name: store.line(n)["person"] for name, n in lines.items()}


def test_only_known_people_are_marked_and_manual_marks_stay(tmp_path):
    store, sid, named, stale, lines = setup(tmp_path)
    seen = []
    report, snap = reidentify(store, None, sid, progress=lambda d, t: seen.append((d, t)))
    assert people_of(store, lines) == {"hers": named, "stranger": None, "blurry": None,
                                       "hand": named}
    assert (report.total, report.marked, report.unmarked, report.new_people) == (3, 1, 2, 0)
    assert seen[-1] == (3, 3) and snap.detached == [stale]
    assert SpeakerBook(store).match(sid, OTHER)[0] is None          # 回头补标不会把他认回来

    undo(store, snap)
    assert people_of(store, lines) == {"hers": stale, "stranger": stale, "blurry": named,
                                       "hand": named}
    assert store.person(stale)["session"] == sid


def test_new_people_need_two_lines_and_undo_removes_them(tmp_path):
    store, sid, _named, _stale, lines = setup(tmp_path)
    for name in ("again",):
        line = store.add_line(sid, "speaker", name, seconds=3)
        store.update_line(line, vec=OTHER.tobytes())
        lines[name] = line
    before = len(store.people())

    class Models:
        def analyse(self, x, loose=False):
            return Analysis(3.0, "", OTHER)

    for name in ("stranger", "again"):
        store.save_audio(lines[name], np.zeros(RATE, np.float32))
    report, snap = reidentify(store, Models(), sid, allow_new=True)
    people = people_of(store, lines)
    assert report.new_people == 1 and people["stranger"] == people["again"] is not None
    assert store.person(people["again"])["number"] > 0
    undo(store, snap)
    assert len(store.people()) == before and store.line(lines["again"])["person"] is None


def test_cancel_puts_everything_back(tmp_path):
    store, sid, _named, stale, lines = setup(tmp_path)
    calls = iter([False, True])
    report, snap = reidentify(store, None, sid, cancelled=lambda: next(calls))
    assert report.cancelled and not snap.rows
    assert people_of(store, lines)["hers"] == stale


def test_without_anyone_known_nothing_is_touched(tmp_path):
    store = HistoryStore(tmp_path / "history")
    sid = store.new_session()
    pid = store.new_person(sid)
    line = store.add_line(sid, "speaker", "x")
    store.update_line(line, person=pid, how="auto")
    report, _snap = reidentify(store, None, sid)
    assert report.no_reference and store.line(line)["person"] == pid
