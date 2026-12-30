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
    engine, events = _engine(tmp_path, monkeypatch, partial_translate=True)
    try:
        engine._screen = ("Hello (你好)", __import__("time").monotonic())
        engine._partial_dst = "Let's"
        engine.show_live_asr("今天一起")
    finally:
        engine.journal.close()
    live = [p for n, p in events if n == "chatbox_live"]
    assert live == [{"text": "Hello (你好)\nLet's(今天一起)"}]


def test_raw_speech_goes_live_by_default(tmp_path, monkeypatch):
    engine, events = _engine(tmp_path, monkeypatch, partial_translate=False)
    try:
        engine.show_live_asr("今天一起")
    finally:
        engine.journal.close()
    assert [p for n, p in events if n == "chatbox_live"] == [{"text": "(今天一起)"}]


def test_nothing_live_when_the_switch_is_off(tmp_path, monkeypatch):
    engine, events = _engine(tmp_path, monkeypatch, partial_translate=False, live_chatbox=False)
    try:
        engine.show_live_asr("今天一起")
    finally:
        engine.journal.close()
    assert [p for n, p in events if n == "chatbox_live"] == [{"text": ""}]


def test_draft_translation_still_shows_with_raw_off(tmp_path, monkeypatch):
    engine, events = _engine(tmp_path, monkeypatch, partial_translate=True, live_chatbox=False)
    try:
        engine._partial_dst = "Let's"
        engine.show_live_asr("今天一起")
    finally:
        engine.journal.close()
    assert [p for n, p in events if n == "chatbox_live"] == [{"text": "Let's(今天一起)"}]

def test_pending_source_follows_the_bubble_format():
    from lcsay import chunking

    assert chunking.format_pending("你好。") == "(你好)"
    assert chunking.format_pending("你好", source_first=True) == "你好"
    assert chunking.format_pending("你好", show_source=False) == ""
    try:
        chunking.set_template("🎤 {translation1} 【{original}】")
        assert chunking.format_pending("你好") == "🎤 【你好】"
        chunking.set_template("{original} ({translation1})")
        assert chunking.format_pending("你好") == "你好"
        chunking.set_template("🗨 {translation1}")
        assert chunking.format_pending("你好") == ""
    finally:
        chunking.set_template("")


def test_translation_only_never_shows_the_raw_speech(tmp_path, monkeypatch):
    engine, events = _engine(tmp_path, monkeypatch, partial_translate=False, show_source=False)
    try:
        engine.show_live_asr("今天一起")
    finally:
        engine.journal.close()
    assert [p for n, p in events if n == "chatbox_live"] == [{"text": ""}]


def test_raw_speech_stays_plain_without_translation(tmp_path, monkeypatch):
    engine, events = _engine(tmp_path, monkeypatch, translate_enabled=False)
    try:
        engine.show_live_asr("今天一起")
    finally:
        engine.journal.close()
    assert [p for n, p in events if n == "chatbox_live"] == [{"text": "今天一起"}]
