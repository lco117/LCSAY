"""首页气泡放的就是发给 VRChat 的那串字。"""

from __future__ import annotations

from lcsay.engine import Engine
from lcsay.settings import Settings


def _engine(tmp_path, monkeypatch, **kw):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    settings = Settings(osc_enabled=False, **kw)
    engine = Engine(lambda: settings)
    events: list[tuple[str, dict]] = []
    engine.emit = lambda name, payload=None: events.append((name, payload))   # type: ignore[method-assign]
    return engine, events


def test_live_text_event_matches_what_would_be_sent(tmp_path, monkeypatch):
    engine, events = _engine(tmp_path, monkeypatch, chatbox_live_asr=True)
    try:
        engine._screen = ("Hello (你好)", __import__("time").monotonic())
        engine.show_live_asr("今天一起")
    finally:
        engine.journal.close()
    live = [p for n, p in events if n == "chatbox_live"]
    assert live == [{"text": "Hello (你好)\n今天一起…"}]


def test_nothing_live_is_reported_as_empty(tmp_path, monkeypatch):
    engine, events = _engine(tmp_path, monkeypatch, chatbox_live_asr=False)
    try:
        engine.show_live_asr("今天一起")
    finally:
        engine.journal.close()
    assert [p for n, p in events if n == "chatbox_live"] == [{"text": ""}]
