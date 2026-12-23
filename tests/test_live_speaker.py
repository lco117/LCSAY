"""边说边认人：中途换人时，人名要标在对的那一行上。"""

from __future__ import annotations

import threading
import types

import numpy as np
import pytest

import lcsay.live_speaker as live_speaker
from lcsay.live_speaker import LiveSpeaker

VOICE = np.array([1.0, 0.0], dtype=np.float32)


class Journal:
    session = "s"

    def __init__(self) -> None:
        self.speaker_lock = threading.Lock()
        self.store = types.SimpleNamespace(person=lambda pid: {"number": pid, "name": ""})
        self.make_vad = lambda: types.SimpleNamespace(reset=lambda: None)

    def book(self):
        return types.SimpleNamespace(_candidates=lambda _session, _shown: {2: [VOICE]})


@pytest.fixture
def make(monkeypatch):
    monkeypatch.setattr(LiveSpeaker, "_run", lambda self: None)      # 不开线程，一步一步来
    monkeypatch.setattr(live_speaker, "score", lambda prints, vec: float(prints[0] @ vec))
    monkeypatch.setattr(live_speaker, "thresholds", lambda: (0.5, 0.05))

    def build(cut_ok: bool):
        events: list[dict] = []
        live = LiveSpeaker(Journal(), lambda _name, data: events.append(data), lambda _at: cut_ok)
        live.feed(np.zeros(32000, dtype=np.float32))
        return live, events

    return build


def test_the_new_name_waits_until_the_previous_line_is_finished(make):
    live, events = make(cut_ok=True)
    live._turn(16000, 16000)
    assert events == []                         # 切开了：前一行还是前一个人说的，不动它
    live._windows = [(0, VOICE)]
    live._guess()
    assert events == []                         # 前一行还没定稿，现在报会标到它头上
    live.finished()
    live._guess()
    assert [e["number"] for e in events] == [2]


def test_a_change_that_cannot_be_cut_takes_the_name_back(make):
    """切不开时两个人的话留在同一行：先把猜的人名撤掉。"""
    live, events = make(cut_ok=False)
    live._turn(16000, 16000)
    assert [e["number"] for e in events] == [0]
    live._windows = [(0, VOICE)]
    live._guess()
    assert [e["number"] for e in events] == [0, 2]
