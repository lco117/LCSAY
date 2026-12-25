"""对方说的本来就是我的语言：不翻译，原话直接显示。"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from conftest import FakeTranslator

from lcsay import langguess
from lcsay.engine import Engine
from lcsay.incr import IncrementalTranslator
from lcsay.settings import Settings
from lcsay.stream_asr import RollingStreamASR


@pytest.mark.parametrize(("text", "lang", "heard", "same"), [
    ("你好。", "zh", "zh", True),                          # 模型说是中文，字形也是
    ("就是那个 GitHub 上面的 issue 你看了吗", "zh", "zh", True),   # 夹几个外文单词还是中文
    ("你知道， sometimes everyone here is just from China.", "zh", "zh", False),   # 一半是英语
    ("a、佢係边度呀", "zh", "zh", False),                   # 粤语口语，普通话听众看不懂
    ("大丈夫。", "zh", "ja", False),                        # 字形像中文，模型说是日语
    ("我们走吧", "zh", "", True),                           # 没有语言标记，靠常用字认
    ("設定", "zh", "", False),                              # 纯汉字的日文菜单分不出来：照常翻
    ("駅前広場", "zh", "", False),
    ("はい。", "ja", "", True),
    ("그니까 왜 그래?", "ko", "", True),
    ("Yeah.", "en", "en", True),
    ("Yeah.", "en", "", False),                             # 太短，看不出是哪种拉丁字母语言
    ("I think you should do that", "en", "", True),
    ("Bonjour mon ami, comment vas tu", "en", "", False),
    ("666", "zh", "zh", False),
    ("", "zh", "zh", False),
])
def test_what_counts_as_already_my_language(text, lang, heard, same):
    assert langguess.already(text, lang, heard) is same


def _queue(settings, fake, published):
    return IncrementalTranslator(
        translator_factory=lambda *_a: fake, config_provider=lambda: settings,
        on_published=lambda dst, src, metrics: published.append((src, dst, metrics)))


def _settings(**kw):
    kw.setdefault("skip_same_lang", True)               # 默认关，这里测的是打开之后
    return Settings(target_lang="en", source_lang="zh", speaker_target_lang="zh",
                    speaker_source_lang="auto", **kw)


def _run(settings, *lines):
    fake, published = FakeTranslator(), []
    queue = _queue(settings, fake, published)
    queue.begin()
    for text, channel, heard in lines:
        queue.feed(text, channel=channel, meta={"heard": heard} if heard else None)
    queue.end(wait_s=5.0)
    return fake.calls, {src: dst for src, dst, _m in published}


def test_lines_already_in_my_language_skip_the_translator():
    calls, shown = _run(_settings(), ("你好呀", "speaker", "zh"), ("hello there", "speaker", "en"))
    assert calls == ["hello there"]
    assert shown == {"你好呀": "你好呀", "hello there": "JA:hello there"}


def test_my_own_words_are_always_translated():
    """我说的话是发给对方看的：说的就是目标语言，也要按原来的规矩走翻译。"""
    calls, _shown = _run(_settings(), ("hello there", "mic", "en"))
    assert calls == ["hello there"]


def test_off_by_default():
    assert Settings().skip_same_lang is False
    calls, _shown = _run(_settings(skip_same_lang=False), ("你好呀", "speaker", "zh"))
    assert calls == ["你好呀"]


def test_my_language_is_the_target_of_the_speaker_channel():
    """看的是扬声器通道自己的目标语言，不是麦克风那边要翻成的语言。"""
    calls, _shown = _run(_settings(), ("I think you should do that", "speaker", "en"))
    assert calls == ["I think you should do that"]


def test_traditional_reader_gets_traditional_without_a_request():
    settings = _settings()
    settings.speaker_target_lang = "zh-Hant"
    calls, shown = _run(settings, ("这里的软件你看看", "speaker", "zh"))
    assert calls == [] and shown == {"这里的软件你看看": "這裡的軟體你看看"}


def test_half_a_line_is_shown_at_once_and_never_sent():
    events: list[tuple[str, dict]] = []
    settings = _settings(history_enabled=False)
    engine = Engine(lambda: settings, on_event=lambda n, p: events.append((n, p)))
    asked: list[str] = []
    engine._translate_partial = lambda _channel, text: asked.append(text) or "译文"
    engine._speaker_rolling = SimpleNamespace(heard_lang=lambda _text: "zh")
    engine._on_speaker_partial("今天我们", "去哪")
    drafts = [p["dst"] for n, p in events if n == "partial_translation"]
    assert drafts == ["今天我们"]                  # 定下来几个字就是几个字，猜的不算
    time.sleep(0.1)
    assert asked == []
    engine.close()


def test_recognizer_remembers_the_language_of_each_result():
    """定稿可能就是上一次预览的那份结果：语言标记要按文字找得回来。"""
    asr = SimpleNamespace(transcribe=lambda _pcm: SimpleNamespace(
        text="你好呀", language="zh", infer_seconds=0.01, truncated=False))
    rolling = RollingStreamASR(asr)
    rolling._note_lang("你好呀", "zh")
    rolling._note_lang("no tag", None)
    assert rolling.heard_lang(" 你好呀 ") == "zh"
    assert rolling.heard_lang("no tag") == "" == rolling.heard_lang("没见过")
    for n in range(100):
        rolling._note_lang(str(n), "en")
    assert len(rolling._heard) < 50
