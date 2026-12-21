"""重发上一句气泡：发出去的是上次那几页本身，该让路的时候不动。"""

from __future__ import annotations

import threading
import time

import pytest

from lcsay.engine import Engine
from lcsay.settings import Settings


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def wait_turn(self, _gap: float) -> float:
        return 0.0

    def send(self, text: str) -> str:
        self.sent.append(text)
        return text


@pytest.fixture()
def engine(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    settings = Settings(osc_enabled=True, min_interval_s=0.5, page_hold_s=3.0)
    built = Engine(lambda: settings)
    built.cfg = settings
    built.sender = FakeSender()
    built._sender = lambda _s: built.sender          # type: ignore[method-assign]
    built.events = []
    built.emit = lambda name, payload=None: built.events.append((name, payload))  # type: ignore[method-assign]
    yield built
    built.journal.close()


def said(*pages: str, channel: str = "mic", src: str = "你好") -> dict:
    return {"channel": channel, "src": src,
            "chatbox": [{"args": [page, True, False]} for page in pages]}


def wait_for(engine) -> None:
    deadline = time.monotonic() + 5.0
    for thread in threading.enumerate():
        if thread.name == "chatbox-repeat":
            thread.join(max(0.0, deadline - time.monotonic()))


def test_repeats_every_page_of_the_last_thing_i_said(engine):
    engine.recent = [said("old"), said("page one", "page two"), said("theirs", channel="speaker")]
    assert engine.repeat_last() is True
    wait_for(engine)
    assert engine.sender.sent == ["page one", "page two"]
    pages = [p for name, p in engine.events if name == "chatbox_page"]
    assert [(p["page"], p["pages"]) for p in pages] == [(1, 2), (2, 2)]


def test_nothing_to_repeat(engine):
    assert engine.repeat_last() is False
    engine.recent = [{"channel": "mic", "src": "a", "chatbox": []}]
    assert engine.repeat_last() is False
    assert engine.sender.sent == []


@pytest.mark.parametrize("off", ["osc_enabled", "osc_translation"])
def test_stays_quiet_when_bubbles_are_off(engine, off):
    engine.recent = [said("hi")]
    setattr(engine.cfg, off, False)
    assert engine.repeat_last() is False


def test_does_not_cut_in_front_of_queued_sentences(engine):
    engine.recent = [said("hi")]
    engine._incr.unsent = lambda: 1
    assert engine.repeat_last() is False
