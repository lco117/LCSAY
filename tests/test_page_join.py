"""翻页的最后一页常常只剩半句：下一句放得下就拼在一起，不另起一条。"""

from __future__ import annotations

import time

from conftest import FakeTranslator

from lcsay.incr import IncrementalTranslator

LONG = "word " * 38 + "end"            # 193 字：一页装不下，剩下几十个字


def build(cfg, table: dict[str, str], pause: float = 0.0):
    sent: list[str] = []
    published: list[tuple[str, dict]] = []

    def send(text, _gap, channel="mic", late=None, **_extra):
        if late is not None:
            time.sleep(pause)                    # 最后一页发出前要等上一页停够时间
            text, _sources = late()
        sent.append(text)
        return {"args": [text, True, False]}

    incr = IncrementalTranslator(
        translator_factory=lambda: FakeTranslator(table=table), config_provider=lambda: cfg,
        on_published=lambda _d, s, m: published.append((s, m)), send=send)
    cfg.show_source = False
    return incr, sent, published


def test_next_sentence_joins_the_last_page(incr_settings):
    incr, sent, _published = build(incr_settings, {"长": LONG, "短": "short one"})
    incr._emit_pairs([(LONG, "长", {}, "mic")])
    assert len(sent) == 2
    tail = sent[1]
    incr._emit_pairs([("short one", "短", {}, "mic")])
    assert sent[2] == f"{tail}\nshort one"


def test_last_page_joins_even_above_the_merge_limit(incr_settings):
    incr_settings.merge_below_chars = 10
    incr, sent, _published = build(incr_settings, {})
    incr._emit_pairs([(LONG, "长", {}, "mic")])
    assert len(sent[1]) > 10
    incr._emit_pairs([("short one", "短", {}, "mic")])
    assert sent[2].startswith(sent[1])


def test_sentence_that_does_not_fit_starts_a_new_bubble(incr_settings):
    incr, sent, _published = build(incr_settings, {})
    incr._emit_pairs([(LONG, "长", {}, "mic")])
    other = "x" * 130
    incr._emit_pairs([(other, "另", {}, "mic")])
    assert sent[2] == other


def test_one_sentence_per_bubble_is_respected(incr_settings):
    incr_settings.batch_sentences = 1
    incr, sent, _published = build(incr_settings, {})
    incr._emit_pairs([(LONG, "长", {}, "mic")])
    incr._emit_pairs([("short one", "短", {}, "mic")])
    assert sent[2] == "short one"


def test_waiting_sentence_goes_out_with_the_last_page(incr_settings):
    """翻页等待时下一句已经翻好：最后一页直接带上它，账目一句不少、顺序不变。"""
    incr, sent, published = build(incr_settings, {"长": LONG, "短": "short one", "尾": "bye"}, 0.8)
    incr.begin()
    incr.feed("长")
    time.sleep(0.6)                              # 过了并句的等待：长句已经单独开始翻页
    incr.feed("短")
    time.sleep(1.2)
    incr.feed("尾")
    result = incr.end(wait_s=5.0)
    assert len(sent) == 3
    assert sent[1].endswith("\nshort one")
    assert sent[2] == f"{sent[1]}\nbye"
    assert [s for s, _m in published] == ["长", "短", "尾"]
    assert published[1][1]["chatbox"][0]["args"][0] == sent[1]
    assert result["pending"] == 0 and incr.unsent() == 0


def test_page_keeps_growing_like_a_normal_bubble(incr_settings):
    """剩下的半句不占并条的字数和句数：后面能接的句子和没翻过页时一样多。"""
    incr_settings.merge_below_chars = 30
    incr_settings.batch_sentences = 3
    incr, sent, _published = build(incr_settings, {})
    incr._emit_pairs([(LONG, "长", {}, "mic")])
    tail = sent[-1]
    assert len(tail) > 30
    for text in ("one", "two", "three", "four"):
        incr._emit_pairs([(text, text, {}, "mic")])
    assert sent[2:] == [f"{tail}\none", f"{tail}\none\ntwo", f"{tail}\none\ntwo\nthree", "four"]


def test_long_and_short_sentence_in_one_batch(incr_settings):
    incr, sent, _published = build(incr_settings, {})
    incr._emit_pairs([(LONG, "长", {}, "mic"), ("short one", "短", {}, "mic")])
    assert len(sent) == 2
    assert sent[1].endswith("end\nshort one")
    incr._emit_pairs([("bye", "尾", {}, "mic")])
    assert sent[2] == f"{sent[1]}\nbye"


def test_long_sentences_keep_filling_the_leftover_page(incr_settings):
    """连着几句都要翻页：每次先填满上一句剩下的那页，一个词都不丢、不重复。"""
    incr, sent, _published = build(incr_settings, {})
    said = [" ".join(f"{name}{i}" for i in range(45)) for name in "abc"]
    start = 0
    pages: list[str] = []
    for text in said:
        incr._emit_pairs([(text, text, {}, "mic")])
        fresh, start = sent[start:], len(sent)
        if pages:
            assert fresh[0].startswith(pages[-1] + "\n")       # 上一句剩下的还在前面
            pages.pop()
        pages += fresh
    assert all(len(page) <= 140 for page in pages)
    assert " ".join(pages).split() == " ".join(said).split()


def test_sentence_that_fits_on_its_own_is_not_cut(incr_settings):
    incr, sent, _published = build(incr_settings, {})
    incr._emit_pairs([(LONG, "长", {}, "mic")])
    whole = "word " * 24 + "end"
    incr._emit_pairs([(whole, "整", {}, "mic")])
    assert sent[2:] == [whole]
