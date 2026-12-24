from __future__ import annotations

import threading
from types import SimpleNamespace

import numpy as np
import pytest

from lcsay import overlap, speaker_models
from lcsay.settings import Settings

FRAME = overlap.SEG_STEP / overlap.RATE


def _frames(*parts):
    """(类别, 秒) 一段段拼成逐帧类别。"""
    return np.concatenate([np.full(round(s / FRAME) + 1, who) for who, s in parts])


@pytest.mark.parametrize(("parts", "expected"), [
    ([(1, 5.0)], False),
    ([(1, 2.0), (0, 0.5), (1, 2.0)], False),
    ([(1, 2.0), (4, 0.2), (1, 2.0)], False),        # 一声短促的「嗯」
    ([(1, 2.0), (5, 0.5), (1, 2.0)], True),         # 抢话
    ([(1, 2.0), (2, 0.3), (1, 2.0)], False),
    ([(1, 2.0), (2, 0.8)], True),                   # 没叠着，但两个人的话并进了一句
    ([(0, 3.0)], False),
])
def test_what_counts_as_several_people(parts, expected):
    assert overlap.crowded(_frames(*parts)) is expected


def _watch(monkeypatch, verdict):
    monkeypatch.setattr(speaker_models, "segmentation_installed", lambda: True)
    got: list = []
    seen = threading.Event()

    def emit(name, data):
        got.append((name, data))
        seen.set()

    watch = overlap.OverlapWatch(emit)
    monkeypatch.setattr(watch, "check", verdict)
    return watch, got, seen


def test_marks_the_line(monkeypatch):
    watch, got, seen = _watch(monkeypatch, lambda audio: len(audio) > 10)
    watch.submit(np.zeros(5, np.float32), "一个人", 1)
    watch.submit(np.zeros(50, np.float32), "两个人", 2)
    assert seen.wait(3)
    watch.close()
    assert got == [("speaker_overlap", {"src": "两个人", "line": 2})]


def test_failure_stops_quietly(monkeypatch):
    def boom(_audio):
        raise RuntimeError("x")

    watch, got, _seen = _watch(monkeypatch, boom)
    watch.submit(np.zeros(5, np.float32), "a")
    watch._thread.join(3)
    watch.submit(np.zeros(5, np.float32), "b")
    watch.close()
    assert not got and watch._broken


def test_without_model_nothing_starts(monkeypatch):
    monkeypatch.setattr(speaker_models, "segmentation_installed", lambda: False)
    watch = overlap.OverlapWatch(lambda *_: None)
    watch.submit(np.zeros(5, np.float32), "a")
    assert watch._thread is None
    watch.close()


def test_mark_shows_in_subtitle_without_speaker_names(qtbot):
    from lcsay.i18n import tr
    from lcsay.ui.pins import feed_pin
    from lcsay.ui.subtitle import SubtitleStore

    store = SubtitleStore()
    for text in ("one", "two"):
        feed_pin(store.feed, "speaker_source", {"text": text})
    feed_pin(store.feed, "speaker_overlap", {"src": "two", "line": 0})
    assert [row.crowd for row in store.feed.rows] == [False, True]
    store.feed.rows[1].dst = "二"
    entry = store.entries(True, 3, 6.0, show_name=False)[-1]
    assert entry.speaker == tr("多人")


def test_several_people_show_only_as_a_group(qtbot):
    from lcsay.i18n import tr
    from lcsay.ui.pins import feed_pin
    from lcsay.ui.subtitle import SubtitleStore

    store = SubtitleStore()
    feed = store.feed
    for number, text in enumerate(("one", "two"), 1):
        feed_pin(feed, "speaker_source", {"text": text, "line": number})
    people = {"src": "one", "line": 1, "number": 1, "name": "小艾",
              "also": [{"name": "", "number": 2}]}
    feed_pin(feed, "speaker_label", people)                 # 声纹切出两个人
    feed_pin(feed, "speaker_label", {"src": "two", "line": 2, "number": 3, "name": "", "also": []})
    feed_pin(feed, "speaker_overlap", {"src": "two", "line": 2})
    for line in (1, 2):                                     # 名牌后到，也不能改成一个人
        feed_pin(feed, "speaker_name_guess", {"name": "Alice", "line": line, "final": True})
    assert [e.speaker for e in store.entries(True, 3, 6.0)] == [tr("多人")] * 2
    assert [text.split(":")[0] for text in feed.copy_text(False, False).splitlines()] == [
        tr("多人")] * 2
    feed_pin(feed, "speaker_label", {**people, "also": []})         # 手动改成一个人
    assert feed.rows[0].speaker == "小艾"


def test_recording_fetches_the_sentence_end_model_only_when_it_is_used(qtbot, monkeypatch):
    from lcsay import turn_end
    from lcsay.ui.context import AppContext
    from lcsay.ui.small_models import SmallModels

    ready: list[str] = []
    monkeypatch.setattr(turn_end, "installed", lambda: "turn" in ready)
    monkeypatch.setattr(turn_end, "download", lambda _p, _c: ready.append("turn"))
    monkeypatch.setattr(speaker_models, "segmentation_installed", lambda: False)
    monkeypatch.setattr(speaker_models, "download_segmentation", lambda _p, _c: ready.append("seg"))
    ctx = AppContext(Settings(caption_turn_end=False))
    models = SmallModels(ctx, parent=ctx)

    def record(asr):
        ctx.engine = SimpleNamespace(asr=asr)
        ctx.bridge.engine_event.emit("state", {"phase": "recording"})

    record(SimpleNamespace())
    assert not models.turn.busy                         # 麦克风这边的开关关着
    ctx.settings.caption_turn_end = True
    record(SimpleNamespace(streaming=True))
    assert not models.turn.busy                         # 在线识别由服务器断句
    ctx.settings.live_caption = False
    record(SimpleNamespace())
    assert not models.turn.busy                         # 不边说边出字，也用不上
    ctx.settings.live_caption = True
    record(SimpleNamespace())
    qtbot.waitUntil(lambda: not models.turn.busy and "turn" in ready, timeout=3000)
    assert ready == ["turn"]                            # 判断多人的只有扬声器通道用


def test_models_download_on_first_use_unless_declined(qtbot, monkeypatch):
    from lcsay import turn_end
    from lcsay.ui.context import AppContext
    from lcsay.ui.small_models import SmallModels

    ready: list[str] = []
    monkeypatch.setattr(turn_end, "installed", lambda: "turn" in ready)
    monkeypatch.setattr(turn_end, "download", lambda _p, _c: ready.append("turn"))
    monkeypatch.setattr(speaker_models, "segmentation_installed", lambda: "seg" in ready)
    monkeypatch.setattr(speaker_models, "download_segmentation", lambda _p, _c: ready.append("seg"))
    ctx = AppContext(Settings())
    models = SmallModels(ctx, parent=ctx)
    models.overlap.declined = True
    ctx.bridge.engine_event.emit("speaker_state", {"on": True})
    qtbot.waitUntil(lambda: not models.turn.busy and "turn" in ready, timeout=3000)
    assert ready == ["turn"]                        # 按过中断的不再自己下
    models.overlap.declined = False
    ctx.settings.speaker_overlap_mark = ctx.settings.speaker_split_voices = False
    models.overlap.ensure()
    assert not models.overlap.busy                  # 用得到它的开关都关着也不下
