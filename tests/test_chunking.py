from __future__ import annotations

import pytest

from lcsay import bubble_layout, chunking
from lcsay.chunking import (
    align_split,
    build_messages,
    cap_pages,
    cut_at,
    format_pair,
    merge_bubble,
    resolve_separator,
    split_for_translation,
    split_sentences,
    strip_tail_period,
)
from lcsay.settings import Settings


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
    _merged2, grew2 = merge_bubble([*list(merged), ("はい", "是")], [("そう", "对")], max_pairs=3)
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

def test_align_split_uses_as_few_pages_as_possible():
    """309 字符的译文曾经翻了 6 页，最后一页只有 4 个字符。"""
    src = "这句话的意思是：如果我落下一滴眼泪，能否换来一点同情？"
    dst = ("El significado de esta frase es: si derramo una lágrima, "
           "¿podría obtener a cambio un poco de compasión?") * 3
    pages = align_split(dst, src, limit=140, show_source=True)

    assert len(pages) == 3
    assert all(len(format_pair(t, s)) <= 140 for t, s in pages)
    # 内容不丢
    assert "".join(t for t, _s in pages) == dst
    assert "".join(s for _t, s in pages) == src


def test_align_split_keeps_pairing():
    pages = align_split("a" * 300, "甲" * 60, limit=140, show_source=True)
    assert len(pages) > 1
    for t, s in pages:
        assert t and s                          # 每页都带自己的原文，不是整段
        assert len(format_pair(t, s)) <= 140


def test_cut_at_prefers_break_points():
    assert cut_at("hello world again", 12) == "hello world "
    assert cut_at("短句。第二句。", 4) == "短句。"
    assert cut_at("abcdefgh", 3) == "abc"       # 找不到断点才硬切
    assert cut_at("", 10) == ""


def test_cap_pages_truncates_tail():
    pairs = [(f"页{i}" + "あ" * 120, f"原{i}") for i in range(8)]
    messages = build_messages(pairs, limit=140)
    assert len(messages) == 8
    capped = cap_pages(messages, 4, limit=140)
    assert len(capped) == 4
    assert capped[-1].text.endswith("…")
    assert all(len(m) <= 140 for m in capped)


def test_cap_pages_noop_when_under_limit():
    messages = build_messages([("你好", "hello")], limit=140)
    assert cap_pages(messages, 10, 140) == messages


LONG_EN = ("We went up to the lake before sunrise, and the whole valley was still covered in fog. "
           "Next time you should come with us, because the view from the bridge is amazing.")
LONG_JA = ("日の出前に湖まで登ったら、谷全体がまだ霧に包まれていました。"
           "次は一緒に来てください、橋からの眺めが本当にすごいので。")
LONG_ZH = "我们日出前就爬到了湖边，整个山谷还盖着雾。下次你也一起来，因为桥上看过去特别漂亮。"


def _texts(pairs, **kw):
    return [m.text for m in build_messages(pairs, limit=144, **kw)]


def test_a_long_sentence_turns_the_page_where_a_sentence_ends():
    assert _texts([(LONG_EN, LONG_ZH)]) == [
        "We went up to the lake before sunrise, and the whole valley was still covered in fog "
        "(我们日出前就爬到了湖边，整个山谷还盖着雾)",
        "Next time you should come with us, because the view from the bridge is amazing "
        "(下次你也一起来，因为桥上看过去特别漂亮)"]
    # 没有句号就找逗号，不留下孤零零的半个词组
    english = ("Because most of the time I am inside the room by myself, and there are two more "
               "rooms outside, so it really is needed")
    chinese = "因为大部分时间都是我自己待在房间里面，外面还有另外两个隔间，所以是真的需要"
    pages = _texts([(english, chinese)])
    assert len(pages) == 2
    assert [page.split(" (")[0][-1] for page in pages] == [",", "d"]


def test_each_page_carries_both_languages_and_drops_the_original():
    """两种译文放不进一条：每页都是同一段话的两种语言，不带原文；放得下就照旧带。"""
    both = f"{LONG_EN}\n{LONG_JA}"
    pages = _texts([(both, LONG_ZH)])
    english, japanese = LONG_EN.split(". "), LONG_JA.split("。")
    assert pages == [f"{english[0]}\n{japanese[0]}", f"{english[1][:-1]}\n{japanese[1]}"]
    assert _texts([("See you there\nまたね", "回头见")]) == ["See you there\nまたね\n(回头见)"]
    # 去掉原文就放得下的，不用翻页
    middle = "a" * 60 + "\n" + "b" * 60
    assert _texts([(middle, "原" * 40)]) == [middle]


def test_bilingual_pages_when_there_is_nowhere_good_to_break():
    pages = _texts([("a" * 120 + "\n" + "b" * 80, "c" * 20)])
    assert len(pages) == 2
    for page in pages:
        first, second = page.split("\n")
        assert set(first) == {"a"} and set(second) == {"b"}
    assert "".join(pages).count("a") == 120 and "".join(pages).count("b") == 80


def test_page_breaks_avoid_spelled_out_letters_and_small_kana():
    from lcsay.paging import CLAUSE, HARD, SPACE, STOP, breaks

    assert dict(breaks("Hi there. Bye, now"))[10] == STOP
    assert dict(breaks("Hi there. Bye, now"))[15] == CLAUSE
    assert dict(breaks("Hi there. Bye, now"))[3] == SPACE
    assert dict(breaks("the V R C map"))[6] == HARD
    assert 4 not in dict(breaks("pi 3.14159 ok"))                    # 小数点不是句号
    word = "らーめんらーめんらーめんらーめん"
    assert all(word[at] != "ー" for at, _cost in breaks(word)[1:-1])


def test_the_leftover_page_is_filled_only_up_to_a_good_break():
    short = ("Sure, that works for me", "可以，我没问题")
    first, *rest = _texts([short, (LONG_EN, LONG_ZH)])
    assert first.startswith("Sure, that works for me (可以，我没问题)\nWe went up to the lake")
    assert first.endswith("covered in fog (我们日出前就爬到了湖边，整个山谷还盖着雾)")
    assert len(rest) == 1 and rest[0].startswith("Next time you should come with us")


def test_source_first_without_the_original_has_no_brackets(custom_template):
    custom_template("{original}\\n({translation1}\\n{translation2})")
    pages = _texts([(f"{LONG_EN}\n{LONG_JA}", LONG_ZH)], source_first=True)
    assert len(pages) == 2 and not any("(" in page or ")" in page for page in pages)
    short = _texts([("See you\nまたね", "回头见")], source_first=True)
    assert short == ["回头见\n(See you\nまたね)"]


def test_source_first_puts_the_translation_in_brackets():
    assert format_pair("Hello", "你好", source_first=True) == "你好 (Hello)"
    assert format_pair("Hello", "你好") == "Hello (你好)"                  # 默认不变
    assert format_pair("Hello", "你好", show_source=False, source_first=True) == "Hello"
    assert format_pair("Hello", "", source_first=True) == "Hello"
    assert format_pair("Hola\nHello", "你好", source_first=True) == "你好 (Hola / Hello)"
    from lcsay.chunking import Inline

    assert format_pair("こんにちは", "你好", roman=Inline("konnichiwa"),
                       source_first=True) == "你好 (こんにちは [konnichiwa])"
    assert format_pair("こんにちは", "你好", roman="konnichiwa",
                       source_first=True) == "你好\n(こんにちは)\nkonnichiwa"


def test_source_first_messages_and_pages_still_fit_the_limit():
    pairs = [("Hello there", "你好呀"), ("How are you", "你好吗")]
    messages = build_messages(pairs, limit=140, source_first=True)
    assert [m.text for m in messages] == ["你好呀 (Hello there)\n你好吗 (How are you)"]
    long_pair = [("word " * 60, "这是一个很长的句子，" * 12)]
    pages = build_messages(long_pair, limit=100, source_first=True)
    assert len(pages) > 1 and all(len(m.text) <= 100 for m in pages)
    assert all(m.text.startswith("这") for m in pages)
    merged, grew = merge_bubble([("Hi", "嗨")], [("Yo", "哟")], source_first=True)
    assert grew and merged == [("Hi", "嗨"), ("Yo", "哟")]


def test_engine_preview_and_clipboard_follow_the_setting(tmp_path, monkeypatch):
    from lcsay.engine import Engine
    from lcsay.settings import Settings

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    # 气泡默认直接接着；剪贴板照旧带空格
    for flipped, bubble, clipboard in ((False, "Hello(你好)", "Hello (你好)"),
                                       (True, "你好(Hello)", "你好 (Hello)")):
        settings = Settings(source_first=flipped, clipboard_mode="both")
        engine = Engine(lambda s=settings: s)
        try:
            assert engine.preview_messages([("Hello", "你好")]) == [bubble]
            assert engine.clipboard_payload([("Hello", "你好")]) == clipboard
        finally:
            engine.journal.close()


def test_original_only_template_keeps_the_sentence_after_paging():
    from lcsay import chunking
    try:
        chunking.set_template("拉玛：{original}")
        got = [m.text for m in chunking.build_messages([("你好", "你好"), ("在吗", "在吗")])]
        assert got == ["拉玛：你好\n拉玛：在吗"]
    finally:
        chunking.set_template("")


def test_same_text_kept_when_translating():
    from lcsay import chunking
    chunking.set_keep_same(True)          # 夹具负责复位
    assert [m.text for m in chunking.build_messages([("你好", "你好")])] == ["你好 (你好)"]
    chunking.set_keep_same(False)
    assert [m.text for m in chunking.build_messages([("你好", "你好")])] == ["你好"]


def test_template_can_place_each_language():
    from lcsay import chunking
    try:
        chunking.set_template("{translation1}\\n[{translation2}]\\n({original})")
        assert chunking.format_pair("こんにちは\nHello", "你好") == "こんにちは\n[Hello]\n(你好)"
        assert chunking.format_pair("こんにちは", "你好") == "こんにちは\n(你好)"
    finally:
        chunking.set_template("")


def test_template_old_names_and_board_variables():
    assert chunking.clean_template("{译文} / {原文}") == (
        "{translation1} {translation2} / {original}")
    assert chunking.extra_tokens("{translation1} {time} ({song})") == ["{time}", "{song}"]
    try:
        chunking.set_template("{translation1} {time} ({song})")
        chunking.set_extras({"time": "12:00", "song": ""})
        assert format_pair("Hola", "你好") == "Hola 12:00"
    finally:
        chunking.set_template("")
        chunking.set_extras({})


def test_template_is_the_only_layout():
    """写了什么发什么：读音按变量放，没写就不发，软件不另起行。"""
    roman = chunking.PerLine(["konnichiwa"], {"romanized_reading": "konnichiwa"})
    two = "こんにちは\nHello"
    for template, expected in (
            ("{translation1} {romanized_reading} {translation2} ({original})",
             "こんにちは konnichiwa Hello (你好)"),
            ("{translation1}{romanized_reading}({original})", "こんにちはkonnichiwa(你好)"),
            ("{translation1}\\n{pinyin_reading}\\n({original})", "こんにちは\n(你好)"),
            ("{translation1}", "こんにちは")):
        assert format_pair(two, "你好", roman=roman, template=template) == expected


def test_preset_follows_buttons_and_switches():
    s = Settings(source_lang="zh", target_lang="ja")
    assert bubble_layout.preset(s) == "{translation1}({original})"
    s.ja_bubble_enabled = s.pinyin_source_enabled = True
    assert bubble_layout.preset(s, separator="") == (
        "{translation1}({original})\\n{romanized_reading}\\n{original_pinyin_reading}")
    assert bubble_layout.preset(s, reading_separator=" ") == (
        "{translation1}({original}) {romanized_reading} {original_pinyin_reading}")
    s.ja_reading, s.second_lang_enabled, s.second_target_lang = "kana", True, "en"
    assert bubble_layout.preset(s, "both").startswith(
        "{translation1}\\n{translation2}\\n({original})")
    assert bubble_layout.preset(s, "translation", "\\n") == (
        "{translation1}\\n{translation2}\\n{hiragana_reading}")


@pytest.fixture()
def custom_template():
    """模板是模块级的全局规则：用完复原，别影响别的用例。"""
    yield chunking.set_template
    chunking.set_template("")


def test_template_cleanup_keeps_punctuation_inside_the_text(custom_template):
    custom_template("{原文} → {译文}")
    assert chunking.format_pair("-5 degrees /", "") == "-5 degrees /"
    custom_template("【{译文}】 | {原文}")
    assert chunking.format_pair(": yes -", "") == "【: yes -】"


@pytest.mark.parametrize("show_source", [True, False])
def test_template_longer_than_the_limit_still_terminates(custom_template, show_source):
    custom_template("*" * 70 + "{译文}{原文}")
    for pairs in ([("", "啊" * 90)], [("hello " * 20, "啊" * 90)]):
        for roman in (None, lambda t: "pin " * len(t)):
            out = chunking.build_messages(pairs, limit=20, show_source=show_source,
                                          romanize=roman, source_romanize=roman)
            assert all(len(m.text) <= 20 for m in out)


@pytest.mark.parametrize(("template", "source_first"), [("{原文} → {译文}", False), ("", True)])
def test_bilingual_bubble_is_not_truncated(custom_template, template, source_first):
    """双语两行套上模板 / 括号后超长时要排得下，不能把尾巴截掉。"""
    custom_template(template)
    translated, source = "啊" * 50 + "\nhello", "。/"
    out = chunking.build_messages([(translated, source)], limit=60, source_first=source_first)
    sent = "".join(m.text for m in out)
    assert all(len(m.text) <= 60 for m in out)
    assert "hello" in sent and sent.count("啊") == 50
