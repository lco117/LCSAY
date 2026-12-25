"""有人叫我时提醒：听得出名字、只提醒一次、字幕圈出来。"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from lcsay import mention
from lcsay.engine import Engine
from lcsay.settings import Settings


@pytest.mark.parametrize(("text", "names", "hit"), [
    ("小李你在吗", "小李", "小李"),
    ("小丽你在吗？", "小李", "小李"),                          # 听成同音字
    ("我们去晓丽家玩", "小李", "小李"),                        # 读音一样分不开，宁可多提醒一次
    ("我们一起去玩", "小李", ""),
    ("Hey Verstop, come here!", "verstop", "verstop"),
    ("hey ver stop come here", "Verstop", "Verstop"),          # 听成两个词
    ("hey Vestop", "Verstop", "Verstop"),                      # 少听一个字母
    ("hey Worstop", "Verstop", ""),                            # 开头就不一样
    ("I can see you", "Lee", ""),
    ("ask Lea about it", "Lee", ""),                           # 太短，差一个字母就是别人
    ("it's Lee's turn", "Lee", "Lee"),
    ("ヤマダさん、こっち", "やまだ", "やまだ"),
    ("야 민수야", "민수", "민수"),
    ("Ｖｅｒｓｔｏｐ さん", "verstop", "verstop"),                # 全角
    ("随便说点什么", "", ""),
])
def test_who_is_being_called(text, names, hit):
    assert mention.find(text, mention.words_of(names)) == hit


def test_words_are_split_and_deduplicated():
    assert mention.words_of(" 小李，verstop; 老李、小李\n") == ("小李", "verstop", "老李")
    assert mention.words_of("") == ()


def _watch(**kw):
    settings = SimpleNamespace(mention_words="小李", mention_sound=True, **kw)
    told: list[tuple] = []
    rings: list[int] = []
    clock = SimpleNamespace(now=0.0)
    watch = mention.Mention(lambda: settings, lambda *a: told.append(a), lambda: rings.append(1),
                            clock=lambda: clock.now)
    return watch, told, rings, clock, settings


def test_told_once_per_line_and_as_soon_as_the_name_is_certain():
    watch, told, rings, clock, _s = _watch()
    watch.hear("哎小")
    assert not told
    watch.hear("哎小李")
    watch.hear("哎小李你过来")
    watch.finish("哎小李你过来一下", 7)
    assert told == [("小李", "哎小李", 0, False)] and rings == [1]
    clock.now += 1
    watch.finish("小李！", 8)                       # 没有半句：说完才听出来，也要标上
    assert told[-1] == ("小李", "小李！", 8, True)
    assert rings == [1]                             # 一直叫的时候不一直响
    clock.now += 10
    watch.hear("小李")
    assert rings == [1, 1]


def test_sound_can_be_off_and_no_names_means_nothing():
    watch, told, rings, _clock, settings = _watch()
    settings.mention_sound = False
    watch.hear("小李")
    assert told and not rings
    settings.mention_words = ""
    watch.finish("小李", 0)
    watch.finish("小李", 0)
    assert len(told) == 1


def test_the_bell_is_only_for_me():
    settings = SimpleNamespace(playback_device="耳机", send_sound_cable=True, mention_volume=0.3)
    bell = mention.Bell(lambda: settings)
    assert bell.targets() == ["耳机"] and bell.sound() == ("", 0.3)
    pcm = mention.synth_bell()
    assert pcm.shape[1] == 2 and pcm.dtype == np.float32
    assert 0.5 < np.abs(pcm).max() <= 0.7001 and np.abs(pcm[-1]).max() < 0.01


@pytest.mark.parametrize(("volume", "rings"), [(0.0, 0), (0.3, 1)])
def test_muted_bell_is_silent(volume, rings):
    opened = []

    def opener(device, _callback):
        opened.append(device)
        raise OSError("测试里不真的出声")

    settings = SimpleNamespace(playback_device="耳机", mention_volume=volume)
    mention.Bell(lambda: settings, opener=opener)._play()
    assert len(opened) == rings


def test_engine_reports_the_line_that_called_me():
    events: list[tuple[str, dict]] = []
    settings = Settings(mention_words="小李", mention_sound=False, history_enabled=False)
    engine = Engine(lambda: settings, on_event=lambda n, p: events.append((n, p)))
    engine.feed_sentence = lambda *_a, **_k: None
    engine._on_speaker_partial("小李你", "在吗")
    engine._on_speaker_final("小李你在吗？")
    engine._on_speaker_final("小丽来了没")
    called = [p for n, p in events if n == "speaker_called"]
    assert [(p["src"], p["final"]) for p in called] == [("小李你", False), ("小丽来了没", True)]
    engine.close()


def test_called_line_is_framed_and_stays_longer(qtbot):
    from lcsay.ui.pins import feed_pin
    from lcsay.ui.subtitle import SubtitleStore

    clock = SimpleNamespace(now=100.0)
    store = SubtitleStore(lambda: clock.now)
    for text, called in (("小李你在吗", True), ("今天真冷啊", False)):
        feed_pin(store.feed, "speaker_caption", {"stable": text, "tentative": ""})
        if called:
            feed_pin(store.feed, "speaker_called", {"src": text, "line": 0, "final": False})
        feed_pin(store.feed, "speaker_caption", {"stable": text, "final": True, "line": 0})
        feed_pin(store.feed, "pin", {"text": text, "meta": {"src": text}}, append="pin")
    shown = store.entries(True, 3, 6.0)
    assert [e.called for e in shown] == [True, False]
    clock.now += 7
    assert [e.called for e in store.entries(True, 3, 6.0)] == [True, False]    # 后来的不能先走
    clock.now += 6
    assert store.entries(True, 3, 6.0) == []


def test_only_the_named_line_is_marked_when_it_is_found_after_the_fact(qtbot):
    from lcsay.ui.pin_window import PinFeed

    feed = PinFeed()
    feed.add_source("第一句", 1)
    feed.add_source("小李", 2)
    feed.set_called("小李", 2, True)
    feed.set_called("没有这句", 9, True)
    feed.set_called("说到一半，但那行已经没了", 0, False)
    assert [row.called for row in feed.rows] == [False, True]
