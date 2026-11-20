from __future__ import annotations

from lcsay.chunking import (build_messages, format_pair, merge_bubble,
                              resolve_separator, split_for_translation, split_sentences,
                              strip_tail_period)


def test_strip_tail_period_only_tail():
    assert strip_tail_period("こんにちは。") == "こんにちは"
    assert strip_tail_period("元気？") == "元気？"
    assert strip_tail_period("1.5 倍") == "1.5 倍"


def test_format_pair_variants():
    assert format_pair("Hola。", "你好。") == "Hola (你好)"
    assert format_pair("Hola", "你好", show_source=False) == "Hola"
    assert format_pair("Hola", "") == "Hola"


def test_build_messages_respects_limit():
    pairs = [("あ" * 30, "甲" * 10)] * 6
    messages = build_messages(pairs, limit=80)
    assert messages
    assert all(len(m) <= 80 for m in messages)
    # 译文与原文不拆散：每条消息里括号数与 pairs 数一致
    assert sum(len(m.pairs) for m in messages) == 6


def test_merge_bubble_grows_until_cap():
    prev = [("こんにちは", "你好")]
    merged, grew = merge_bubble(prev, [("元気？", "你好吗")], max_pairs=3)
    assert grew is True
    assert len(merged) == 2
    merged2, grew2 = merge_bubble(list(merged) + [("はい", "是")], [("そう", "对")], max_pairs=3)
    assert grew2 is False


def test_separator_aliases():
    assert resolve_separator("space") == " "
    assert resolve_separator("nl") == chr(10)
    assert resolve_separator("\n") == chr(10)
    assert resolve_separator(" | ") == " | "


def test_split_sentences_keeps_punctuation():
    assert split_sentences("你好。今天不错！") == ["你好。", "今天不错！"]


def test_split_for_translation_caps_length():
    text = "第一句话。" * 5 + "长" * 200
    parts = split_for_translation(text, max_source_chars=48)
    assert parts
    assert all(len(p) <= 48 for p in parts)
    assert "".join(parts).replace(" ", "") == text.replace(" ", "")

def test_separator_none_joins_without_any_gap():
    """不分行：直接接在后面，既无换行也无空格。"""
    assert resolve_separator("none") == ""
    assert resolve_separator("off") == ""
    assert resolve_separator("direct") == ""
    assert resolve_separator("") == ""

    pairs = [("Hola", "你好"), ("Adios", "再见")]
    joined = build_messages(pairs, separator="none")[0].text
    assert joined == "Hola (你好)Adios (再见)"
    assert chr(10) not in joined
