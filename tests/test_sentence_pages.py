"""一次说了好几句、气泡放不下：先在原话的句末分段再翻，不断在逗号；看板留着时先给它留地方。"""

from __future__ import annotations

import pytest
from conftest import FakeTranslator

from lcsay import board, sentence_pages
from lcsay.incr import IncrementalTranslator

FIRST = "我今天很开心，遇到了你。但是我却很伤心，为什么呢？"
SECOND = "因为你不在我身边，如果你不在我身边，我会很难过。"
THIRD = "因为1+1+2，而我没有你更2。"
TABLE = {
    FIRST: "I am so happy today, I met you. But I am also very sad, and do you know why?",
    SECOND: "Because you are not here with me, and without you by my side I will be so sad.",
    THIRD: "Because of 1+1+2, and without you I am even sillier.",
}


def run(cfg, said: str, table: dict[str, str], **kw):
    sent, published, fake = [], [], FakeTranslator(table=table)
    incr = IncrementalTranslator(
        translator_factory=lambda: fake, config_provider=lambda: cfg,
        on_published=lambda d, s, m: published.append((d, s)),
        send=lambda text, _gap, **_kw: sent.append(text), **kw)
    incr.begin()
    incr.feed(said)
    assert incr.wait_drained(8.0)
    incr.end(wait_s=1.0)
    return sent, published, fake


def test_a_long_turn_breaks_at_the_last_sentence_end_that_fits(incr_settings):
    incr_settings.target_lang = "en"
    sent, published, fake = run(incr_settings, FIRST + SECOND + THIRD, TABLE)
    assert sorted(fake.calls) == sorted(TABLE)                    # 分好段再翻，一段一次
    assert len(sent) == 3 and all(len(text) <= 140 for text in sent)
    for text, (src, dst) in zip(sent, TABLE.items(), strict=True):
        assert text == f"{dst.rstrip('.')} ({src.rstrip('。')})"
    assert published == [(" ".join(TABLE.values()), FIRST + SECOND + THIRD)]     # 历史里还是一句


def test_what_fits_stays_in_one_bubble(incr_settings):
    incr_settings.target_lang = "ja"
    _sent, _published, fake = run(incr_settings, FIRST, {})
    assert fake.calls == [FIRST]


def test_a_translation_longer_than_expected_is_split_again(incr_settings):
    incr_settings.target_lang = "ja"                              # 估计放得下，翻出来却很长
    one, two = "我今天很开心，遇到了你。", "但是我却很伤心，为什么呢？"
    sent, _published, fake = run(incr_settings, one + two,
                                 {one + two: "あ" * 150, one: "い" * 80, two: "う" * 80})
    assert sorted(fake.calls) == sorted([one + two, one, two])
    assert [text[0] for text in sent] == ["い", "う"]


def test_one_part_failing_falls_back_to_the_whole(incr_settings):
    incr_settings.target_lang = "en"
    whole = FIRST + SECOND
    _sent, published, _fake = run(incr_settings, whole, {**TABLE, SECOND: "", whole: "All of it"})
    assert published == [("All of it", whole)]


def test_original_only_also_breaks_at_sentence_ends(incr_settings):
    incr_settings.translate_enabled, incr_settings.chunk_limit = False, 134
    parts = ["今天天气很好，" * 9 + "对吧？", "我们去湖边吧，" * 9 + "好不好！"]
    sent, _published, fake = run(incr_settings, "".join(parts) + "走。", {})
    assert not fake.calls
    assert sent == [parts[0] + parts[1], "走"]


@pytest.mark.parametrize(("text", "parts"), [
    ("你好，在吗？在的。", ["你好，在吗？", "在的。"]),
    ("It costs 3.5 dollars. OK?", ["It costs 3.5 dollars.", "OK?"]),
    ("没有句号，就是一句", ["没有句号，就是一句"]),
    ("真的吗？！太好了", ["真的吗？！", "太好了"]), ("", []),
])
def test_commas_are_not_sentence_ends(text, parts):
    assert sentence_pages.sentences(text) == parts


def test_the_board_keeps_its_place_above_every_page(incr_settings):
    """看板留着：分页时先扣掉它，每一页发出去时它都放得下。"""
    incr_settings.target_lang = "en"
    above = "12:30 · 猫咖\n正在听：晴天"
    sent, _published, _fake = run(incr_settings, FIRST + SECOND + THIRD, TABLE, above=lambda: above)
    room, lines = board.room(above, 144)
    assert len(sent) >= 3 and all(len(text) <= room for text in sent)
    assert lines == board.MAX_LINES - 2
    for text in sent:
        whole = board.stack(above, text)
        assert whole.startswith(above + "\n") and len(whole) <= board.MAX_CHARS


def test_a_big_board_gives_up_its_lower_lines_but_never_the_first(incr_settings):
    above = "\n".join(["12:30 猫咖", *("第几行的内容写得很长很长很长" for _ in range(7))])
    room, _lines = board.room(above, 144)
    assert room >= board.SAID_CHARS
    assert board.stack(above, "字" * room).startswith("12:30 猫咖\n")
    assert board.room("", 140) == (140, board.MAX_LINES)
    long_row = "歌" * 120                                          # 只有一行、还特别长：截短
    assert board.stack(long_row, "字" * 72).split("\n")[0].endswith("…")
