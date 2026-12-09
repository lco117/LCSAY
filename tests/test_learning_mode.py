"""学习模式：我说的已经是朗读语言，就不再朗读；其余照常。"""

from __future__ import annotations

import time

import pytest

from lcsay import langguess
from lcsay.incr import IncrementalTranslator
from lcsay.settings import Settings


@pytest.mark.parametrize("text, lang, expected", [
    ("I would like a cup of coffee", "en", True),
    ("Quiero un café, por favor", "en", False),          # 带音标的不算英语
    ("Quiero un café, por favor", "es", True),
    ("你好，今天天气不错", "en", False),
    ("你好，今天天气不错", "zh", True),
    ("你好，今天天气不错", "zh-Hant", True),
    ("今日はいい天気ですね", "ja", True),
    ("今日はいい天気ですね", "zh", False),                # 带假名是日语
    ("안녕하세요 반갑습니다", "ko", True),
    ("Привет, как дела", "ru", True),
    ("Hello 你好你好你好 world", "en", False),            # 混着说，英文不到七成
    ("12345 !!!", "en", False),
    ("", "en", False),
])
def test_script_guess(text, lang, expected):
    assert langguess.matches(text, lang) is expected


class Recorder:
    def __init__(self):
        self.said: list[str] = []
        self.published: list[str] = []


def run(settings, sentences, meta=None):
    """把几句话投进去，收齐朗读和发布两边的结果。"""
    from conftest import FakeTranslator

    out = Recorder()
    incr = IncrementalTranslator(
        translator_factory=lambda *_a: FakeTranslator(),
        config_provider=lambda: settings,
        on_published=lambda dst, src, metrics=None: out.published.append(src),
        send=lambda *a, **k: None,
        on_translated=lambda dst: out.said.append(dst),
    )
    incr.begin()
    for sentence in sentences:
        incr.feed(sentence, dict(meta or {}))
    deadline = time.monotonic() + 5
    while len(out.published) < len(sentences) and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.1)
    incr.end(wait_s=1.0)
    return out


def learning(**kw):
    base = {"tts_enabled": True, "tts_target_lang": "en", "target_lang": "ja",
            "source_lang": "zh", "tts_learning_mode": True}
    base.update(kw)
    return Settings(**base)


def test_speaking_the_reading_language_is_translated_but_not_read_aloud():
    out = run(learning(), ["今天去哪里玩", "Let's go to the park"])
    assert sorted(out.published) == ["Let's go to the park", "今天去哪里玩"]   # 两句都发布
    assert len(out.said) == 1 and "今天去哪里玩" in out.said[0]               # 只念中文那句的英文


def test_the_switch_off_reads_everything():
    out = run(learning(tts_learning_mode=False), ["今天去哪里玩", "Let's go to the park"])
    assert len(out.said) == 2


def test_typed_text_is_always_read():
    out = run(learning(), ["Let's go to the park"], meta={"typed": True})
    assert len(out.said) == 1
