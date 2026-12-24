"""边说边翻：切哪一段、什么时候翻、定稿后旧结果不许再冒出来，以及气泡里的样子。"""

from __future__ import annotations

import threading
import time

import pytest

from lcsay.engine import Engine
from lcsay.partial import PartialTranslator, goes_back, keep_head, segment
from lcsay.settings import Settings


@pytest.mark.parametrize("stable, tentative, expected", [
    ("", "你好", ""),                                           # 太短
    ("今天天气不错，", "我们", "今天天气不错，"),                  # 切在标点
    ("今天天气不错，", "", "今天天气不错，"),                       # 停在逗号上：稳定了就翻
    ("我想问一下你知不知道", "那个", "我想问一下你知不知道"),        # 没标点用稳定部分
    ("Pi is 3.14 and", " more", "Pi is 3.14 and"),              # 小数点不算句界
    ("I would like to unders", "tand", "I would like to"),      # 不切半个单词
    ("", "今天天气不错，我们", ""),                               # 全是猜的：不翻
    ("今天天气", "不错，我们", "今天天气"),                       # 标点还在猜的那段里：不越过去
])
def test_segment(stable, tentative, expected):
    assert segment(stable, tentative) == expected


def wait_for(condition, timeout=3.0):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "没等到"
        time.sleep(0.01)


def test_translates_growing_segments_and_skips_tiny_changes():
    asked, got = [], []
    partial = PartialTranslator(lambda c, t: asked.append(t) or f"<{t}>",
                                lambda c, s, d: got.append((c, d)), interval=0.0)
    try:
        partial.offer("mic", "今天天气不错，", "我们")
        wait_for(lambda: got)
        partial.offer("mic", "今天天气不错，", "我们出")        # 同一段：不再翻
        partial.offer("mic", "今天天气不错，我们出去走走，", "好")
        wait_for(lambda: len(got) == 2)
        assert asked == ["今天天气不错，", "今天天气不错，我们出去走走，"]
        assert got[-1] == ("mic", "<今天天气不错，我们出去走走，>")
    finally:
        partial.stop()


@pytest.mark.parametrize("last, text, full, back", [
    # 确定的字退回去了，但整句还对得上：显示着的译文没错，别缩回去
    ("Are you AI? That was so funny.", "Are you AI?", "Are you AI? That was so funny. Would", True),
    # 改口了，确定的字还太少：等一等
    ("Because I have a road, I have a road", "Because I", "Because I have a bro and he", True),
    # 改口了，确定的字也差不多了：重翻
    ("Because I have a road, I have", "Because I have a bro", "Because I have a bro. I", False),
    ("我们去吃饭", "我们去吃饭，", "我们去吃饭，然后", True),              # 只多了个标点
    ("我们去吃饭", "我们去看电影吧", "我们去看电影吧", False),
    ("我们去吃饭", "我们去吃面", "我们去吃面", False),                    # 一样长但换了字
])
def test_no_retranslation_while_the_confirmed_words_fall_back(last, text, full, back):
    assert goes_back(last, text, full) is back


def test_finished_sentences_keep_the_translation_already_shown():
    old = ("Hi there! I saw", "嗨！我看见了")
    assert keep_head(*old, "Hi there! I saw a cat.", "你好！我看到一只猫。") == "嗨！我看到一只猫。"
    # 前面那句原文改了：用新的
    assert keep_head(*old, "Hey you! I saw a cat.", "喂！我看到一只猫。") == "喂！我看到一只猫。"
    # 两句被翻成了一句，分不清谁是谁：用新的
    assert keep_head("I think. It's flat.", "我觉得它是平的。", "I think. It's flat. Go.",
                     "我觉得。它是平的。走吧。") == "我觉得。它是平的。走吧。"
    # 没说完的那句照常更新
    assert keep_head("今天天气不错，我们", "It's nice, we", "今天天气不错，我们出去走走。",
                     "Nice day, let's go out.") == "Nice day, let's go out."
    assert keep_head("Pi is 3.14 now. So", "圆周率是 3.14。所以", "Pi is 3.14 now. So what?",
                     "Pi 现在是 3.14。那又怎样？") == "圆周率是 3.14。那又怎样？"


def test_words_already_read_do_not_flicker():
    answers = {"Are you AI? That was so": "你是 AI 吗？那真是",
               "Are you AI? That was so funny. Would": "你是人工智能吗？太好笑了。会"}
    asked, got = [], []
    partial = PartialTranslator(lambda c, t: asked.append(t) or answers[t],
                                lambda c, s, d: got.append(d), interval=0.0)
    try:
        partial.offer("speaker", "Are you AI? That was so", "")
        wait_for(lambda: len(got) == 1)
        partial.offer("speaker", "Are you AI?", " That was so funny.")        # 退回去一截：不翻
        partial.offer("speaker", "Are you AI? That was so funny. Would", " you")
        wait_for(lambda: len(got) == 2)
        assert got == ["你是 AI 吗？那真是", "你是 AI 吗？太好笑了。会"]
        assert len(asked) == 2
        partial.finish("speaker")                                             # 下一句从头来
        answers["Are you AI? Yes"] = "你是人工智能吗？是"
        partial.offer("speaker", "Are you AI? Yes", " I")
        wait_for(lambda: len(got) == 3)
        assert got[-1] == "你是人工智能吗？是"
    finally:
        partial.stop()


def test_a_result_that_arrives_after_the_sentence_ended_is_dropped():
    release, entered, got = threading.Event(), threading.Event(), []

    def slow(_channel, text):
        entered.set()
        release.wait(3)
        return "late"

    partial = PartialTranslator(slow, lambda *a: got.append(a), interval=0.0)
    try:
        partial.offer("mic", "今天天气不错，", "我们")
        assert entered.wait(3)
        partial.finish("mic")
        release.set()
        time.sleep(0.2)
        assert got == []
    finally:
        partial.stop()


def test_stops_hammering_a_broken_service_until_the_next_sentence():
    asked = []
    partial = PartialTranslator(lambda c, t: asked.append(t), lambda *a: None, interval=0.0)
    try:
        for n in range(1, 7):
            partial.offer("mic", "今天天气不错，" * n, "好的")
            time.sleep(0.05)
        assert len(asked) == 3
        partial.finish("mic")
        partial.offer("mic", "换一句话说说看，", "好的")
        wait_for(lambda: len(asked) == 4)
    finally:
        partial.stop()


class FakeSender:
    def __init__(self):
        self.lines: list[str] = []

    def live(self, text):
        self.lines.append(text)
        return True


@pytest.mark.parametrize("show_source, source_first, expected", [
    (False, False, "こんにちは"),
    (True, False, "こんにちは(今天天气不错，我们)"),
    (True, True, "今天天气不错，我们(こんにちは)"),
])
def test_chatbox_shows_the_half_translation_then_clears_it(tmp_path, monkeypatch, show_source,
                                                           source_first, expected):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    settings = Settings(partial_translate=True, osc_enabled=True, show_source=show_source,
                        source_first=source_first)
    events = []
    engine = Engine(lambda: settings, on_event=lambda n, p: events.append((n, p)))
    sender = FakeSender()
    monkeypatch.setattr(engine, "_sender", lambda s: sender)
    try:
        engine.show_live_asr("今天天气不错，我们")
        engine._on_partial_translation("mic", "今天天气不错，", "こんにちは")
        assert sender.lines[-1] == expected
        assert ("partial_translation", {"channel": "mic", "src": "今天天气不错，",
                                        "dst": "こんにちは"}) in events
        engine.finish_partial("mic")
        sender.lines.clear()
        engine.show_live_asr("下一句")
        assert not any("こんにちは" in line for line in sender.lines)
    finally:
        engine.journal.close()
        engine._partial.stop()


def test_off_by_default_asks_for_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    engine = Engine(lambda: Settings())
    called = []
    monkeypatch.setattr(engine._partial, "offer", lambda *a: called.append(a))
    try:
        engine.offer_partial("mic", "今天天气不错，", "我们")
        assert called == []
    finally:
        engine.journal.close()


def test_the_full_translation_replaces_the_half_one_in_the_speaker_window(qtbot):
    pytest.importorskip("PySide6")
    from lcsay.ui.pin_window import PinFeed

    feed = PinFeed()
    feed.update_caption("今天天气不错，", "我们")
    feed.draft_translation("半句")
    feed.finish_caption("今天天气不错，我们走吧", 1)
    assert [(r.dst, r.draft) for r in feed.rows] == [("半句", True)]
    feed.set_translation("整句", {"src": "今天天气不错，我们走吧"})
    assert [(r.dst, r.draft) for r in feed.rows] == [("整句", False)]
