"""翻译时带上前几句：带哪几句、怎么问、带错了怎么办。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from lcsay.incr import IncrementalTranslator
from lcsay.mt_context import FRESH_S, KEEP, MAX_CHARS, Recent, copied, plain_reply
from lcsay.translator import LLMTranslator, TranslatorConfig, TranslatorError


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


def test_only_what_was_said_just_before():
    clock = Clock()
    recent = Recent(clock)
    recent.add("k", (1, 0), "old", "旧的")
    clock.now += FRESH_S + 1
    for n in (1, 3, 2, 4, 5):                                   # 两路并发：第 3 句比第 2 句先翻好
        recent.add("k", (1, n), f"s{n}", f"第 {n} 句")
    assert [src for src, _dst in recent.before("k", (1, 4))] == ["s1", "s2", "s3"][-KEEP:]
    assert [src for src, _dst in recent.before("k")] == ["s3", "s4", "s5"]
    assert recent.before("other") == ()
    clock.now += FRESH_S + 1
    assert recent.before("k") == ()


def test_untranslated_and_long_lines_are_left_out():
    recent = Recent(Clock())
    recent.add("k", (0, 0), "x" * MAX_CHARS, "很长")
    recent.add("k", (0, 1), "OK", "OK")                         # 照抄的带过去等于教它别翻
    recent.add("k", (0, 2), "short", "短的")
    assert recent.before("k") == (("short", "短的"),)


def test_copied_means_the_answer_to_another_sentence():
    studio = "我哥哥在一家游戏工作室工作。"
    before = (("My brother works at a game studio.", studio), ("Mm-hmm.", "嗯。"))
    assert copied("They shipped it last week.", studio, before)
    assert copied("Which language do you find more useful then?", "嗯。", before)
    assert not copied("Yeah.", "嗯。", before)                    # 短应答撞上很正常
    assert not copied("My brother works at the game studio!", studio, before)


@pytest.fixture()
def asked(monkeypatch):
    translator = LLMTranslator(TranslatorConfig(
        base_url="https://example.invalid/v1", api_key="x", source_lang="en", target_lang="zh"))
    bodies: list[list[dict]] = []
    replies: list[str] = []

    def post(body):
        bodies.append(body["messages"])
        return {"choices": [{"message": {"content": replies.pop(0)}, "finish_reason": "stop"}]}

    monkeypatch.setattr(translator, "_post", post)
    yield translator, bodies, replies
    translator.close()


def test_context_is_sent_as_earlier_questions_and_answers(asked):
    translator, bodies, replies = asked
    replies[:] = ["评价很差。", "单独"]
    translator.context = (("They shipped the game.", "他们发布了游戏。"),)
    assert translator.translate_window("It got bad reviews.")[1] == "评价很差。"
    assert [m["role"] for m in bodies[0]] == ["system", "user", "assistant", "user"]
    assert "They shipped the game." in bodies[0][1]["content"]
    assert bodies[0][2]["content"] == "他们发布了游戏。"
    translator.context = ()
    translator.translate_window("Hello there.")
    assert [m["role"] for m in bodies[1]] == ["system", "user"]


@pytest.mark.parametrize("bad", ["他们上周终于发布了那个游戏。", "我靠，" * 60])
def test_a_reply_led_astray_is_asked_again_alone(asked, bad):
    translator, bodies, replies = asked
    replies[:] = [bad, "天哪，我都这么近了。"]
    translator.context = (("They finally shipped that game.", "他们上周终于发布了那个游戏。"),)
    assert translator.translate_window("Whoa, I'm this close.")[1] == "天哪，我都这么近了。"
    assert [len(messages) for messages in bodies] == [4, 2]


@pytest.mark.parametrize(("bad", "kept"), [
    ("他们上周终于发布了那个游戏。", None), ("我靠，" * 60, "我靠，我靠，")])
def test_when_asking_again_fails_a_looping_reply_is_still_shown(asked, monkeypatch, bad, kept):
    translator, _bodies, _replies = asked
    calls = []

    def post(body):
        calls.append(body)
        if len(calls) > 1:
            raise TranslatorError("超过单句时限")
        return {"choices": [{"message": {"content": bad}, "finish_reason": "stop"}]}

    monkeypatch.setattr(translator, "_post", post)
    translator.context = (("They finally shipped that game.", "他们上周终于发布了那个游戏。"),)
    got = translator.translate_window("Whoa, I'm this close.")
    assert len(calls) == 2 and (got and got[1]) == kept


def _run(cfg, lines):
    """按顺序喂几句，返回每句翻译时带着的上文。"""
    seen: list[tuple[str, tuple]] = []

    class Echo:
        last_window_reason = ""
        context: tuple = ()

        def translate_window(self, sentence):
            seen.append((sentence, self.context))
            return (sentence, "译：" + sentence)

    incr = IncrementalTranslator(lambda *_a: Echo(), lambda: cfg)
    for channel, text in lines:
        incr.begin()                                            # 按键说话：一句一个会话
        incr.feed(text, channel=channel)
        assert incr.wait_drained(3)
    incr.end(wait_s=1)
    return dict(seen)


def _cfg(**kw):
    base = {"concurrency": 1, "batch_sentences": 1, "chunk_limit": 140, "page_max": 10,
            "page_hold_s": 0.0, "show_source": False, "separator": "nl", "min_interval_s": 0.0,
            "timeout_s": 2.0, "engine": "index", "source_lang": "zh", "target_lang": "en",
            "speaker_source_lang": "en", "speaker_target_lang": "zh", "cache_enabled": False,
            "translate_context": True}
    return SimpleNamespace(**{**base, **kw})


def test_each_channel_has_its_own_context():
    seen = _run(_cfg(), [("mic", "我买了只猫"), ("speaker", "how cute"), ("mic", "它咬我"),
                         ("speaker", "what's her name")])
    assert seen["我买了只猫"] == () and seen["how cute"] == ()
    assert seen["它咬我"] == (("我买了只猫", "译：我买了只猫"),)
    assert seen["what's her name"] == (("how cute", "译：how cute"),)


def test_only_plain_replies_are_reused_once_there_is_context():
    asked = []

    class Echo:
        last_window_reason = ""
        context: tuple = ()

        def translate_window(self, sentence):
            asked.append(sentence)
            return (sentence, "译：" + sentence)

    incr = IncrementalTranslator(lambda *_a: Echo(), lambda: _cfg(cache_enabled=True))
    incr.begin()
    for text in ("I got a cat.", "Yeah.", "He bit me.", "Yeah.", "He bit me."):
        incr.feed(text, channel="speaker")
        assert incr.wait_drained(3)
    incr.end(wait_s=1)
    assert asked == ["I got a cat.", "Yeah.", "He bit me.", "He bit me."]


@pytest.mark.parametrize("text, plain", [
    ("嗯", True), ("好的。", True), ("Yeah.", True), ("うん", True), ("他咬我", False),
    ("He bit me.", False)])
def test_plain_replies(text, plain):
    assert plain_reply(text) is plain


@pytest.mark.parametrize("off", [{"translate_context": False}, {"engine": "deepl"}])
def test_no_context_when_off_or_pointless(off):
    seen = _run(_cfg(**off), [("mic", "我买了只猫"), ("mic", "它咬我")])
    assert seen["它咬我"] == ()
