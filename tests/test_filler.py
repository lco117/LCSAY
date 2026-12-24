"""对方只「嗯」了一声：开了开关就不上字幕、不翻译，历史照记。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from lcsay.engine import Engine
from lcsay.filler import only_filler
from lcsay.settings import Settings


@pytest.mark.parametrize("text", [
    "嗯。", "哦哦。", "哈哈哈！", "呃，哎。", "うん。", "うーん", "ええと", "はは。",
    "어.", "아하.",
    "Uh huh.", "Mm-hmm.", "Ha ha ha.", "Oh wow."])
def test_sounds_without_meaning(text):
    assert only_filler(text)


@pytest.mark.parametrize("text", [
    "", "…", "对。", "好。", "不。", "嗯，我觉得可以", "啊？", "어?", "はい。", "あお",
    "네.", "하와이.",
    "Yes.", "OK.", "He", "Hey", "Oh my god", "哈喽", "2"])
def test_answers_and_words_stay(text):
    assert not only_filler(text)


@pytest.fixture()
def heard(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    settings = Settings(osc_enabled=False, skip_fillers=True, history_enabled=True,
                        history_audio=False, mention_words="")
    events: list[tuple[str, dict]] = []
    engine = Engine(lambda: settings, on_event=lambda n, p: events.append((n, p)))
    fed: list[str] = []
    monkeypatch.setattr(engine, "feed_sentence", lambda text, *_a, **_k: fed.append(text))
    monkeypatch.setattr(engine, "offer_partial", lambda *_a: None)
    yield SimpleNamespace(engine=engine, settings=settings, events=events, fed=fed)
    engine.close()


def _captions(heard):
    return [(p["stable"], p["tentative"], p["final"]) for n, p in heard.events
            if n == "speaker_caption"]


def test_a_bare_sound_never_reaches_the_screen(heard):
    heard.engine._on_speaker_partial("", "嗯")
    heard.engine._on_speaker_final("嗯。")
    assert not any(stable or tentative for stable, tentative, _final in _captions(heard))
    assert _captions(heard)[-1][2] and heard.fed == []
    store = heard.engine.journal.store
    (session,) = store.sessions()
    assert [line["src"] for line in store.lines(session["id"])] == ["嗯。"]


def test_a_sentence_that_starts_with_a_sound_shows_whole(heard):
    heard.engine._on_speaker_partial("嗯", "")
    heard.engine._on_speaker_partial("嗯，我觉得", "可以")
    heard.engine._on_speaker_final("嗯，我觉得可以。")
    assert _captions(heard) == [("", "", False), ("嗯，我觉得", "可以", False),
                                ("嗯，我觉得可以。", "", True)]
    assert heard.fed == ["嗯，我觉得可以。"]


def test_off_by_default(heard):
    assert Settings().skip_fillers is False
    heard.settings.skip_fillers = False
    heard.engine._on_speaker_final("嗯。")
    assert _captions(heard) == [("嗯。", "", True)] and heard.fed == ["嗯。"]


def test_queue_path_keeps_it_off_the_screen_too(heard):
    job = SimpleNamespace(pcm=None, at=0.0, meta=None)
    result = SimpleNamespace(text="哈哈哈。", infer_seconds=0.1, audio_seconds=1.0, language="zh")
    heard.engine._on_asr_result("speaker", job, result)
    assert heard.fed == [] and "speaker_source" not in [n for n, _p in heard.events]
