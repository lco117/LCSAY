"""拼音：读音、变调、分词、用户词典，以及三行气泡的分页。"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from lcsay import romanize
from lcsay.chunking import build_messages, line_count, merge_bubble
from lcsay.romanize import to_pinyin

ROOT = Path(__file__).resolve().parent


def test_words_are_joined_and_marked():
    assert to_pinyin("今天天气很好。") == "jīntiān tiānqì hěn hǎo."
    assert to_pinyin("西安很大") == "xī'ān hěn dà"
    assert to_pinyin("打开 VRChat 吧！") == "dǎkāi VRChat ba!"


@pytest.mark.parametrize("text,expected", [
    ("不是", "búshì"), ("不好", "bù hǎo"),
    ("一个", "yí gè"), ("一起", "yìqǐ"), ("第一个", "dì yī gè"), ("十一", "shíyī"),
])
def test_bu_and_yi_sandhi(text, expected):
    assert to_pinyin(text).replace(" ", "") == expected.replace(" ", "")


def test_no_third_tone_sandhi():
    assert to_pinyin("你好").replace(" ", "") == "nǐhǎo"


def test_traditional_input_is_annotated_like_simplified():
    assert to_pinyin("這個軟體") == to_pinyin("这个软体")


@pytest.mark.parametrize("text", ["", "hello", "学校に行きます", "학교"])
def test_nothing_for_text_that_is_not_chinese(text):
    assert to_pinyin(text) == ""


def test_user_overrides_win():
    out = to_pinyin("小绫在重庆", "小绫=xiǎo líng\n重庆 = chong2 qing4\n坏行=a")
    assert "xiǎolíng" in out.replace(" ", "") and "chóngqìng" in out.replace(" ", "")
    assert romanize.parse_overrides("坏行=a\n没有等号\nab=a b") == {}


def test_polyphone_accuracy_does_not_regress():
    from pypinyin import Style, pinyin

    mark = re.compile(r"\[([^\]]+)\]")
    total = right = 0
    for line in (ROOT / "data" / "polyphones.txt").read_text("utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        text, wants, pos = "", [], 0
        for m in mark.finditer(line):
            text += line[pos:m.start()]
            wants.append((len(text) - 1, m.group(1)))
            pos = m.end()
        text += line[pos:]
        got = romanize.readings(text)
        assert len(got) == len(text) and pinyin(text, style=Style.TONE)
        for index, want in wants:
            total += 1
            right += got[index] == want
    assert right / total >= 0.90, f"{right}/{total}"


def test_only_chinese_output_on_enabled_channels():
    cfg = SimpleNamespace(pinyin_enabled=True, speaker_pinyin_enabled=False,
                          target_lang="zh-Hant", speaker_target_lang="zh", pinyin_overrides="")
    assert romanize.for_channel(cfg, "mic")("你") == "nǐ"
    assert romanize.for_channel(cfg, "speaker") is None
    assert romanize.for_channel(cfg, "ocr") is None
    cfg.target_lang = "ja"
    assert romanize.for_channel(cfg, "mic") is None


def test_three_line_block():
    [message] = build_messages([("今天天气很好。", "今日はいい天気ですね。")], romanize=to_pinyin)
    assert message.text == "今天天气很好\njīntiān tiānqì hěn hǎo\n(今日はいい天気ですね)"
    [bare] = build_messages([("很好", "いい")], show_source=False, romanize=to_pinyin)
    assert bare.text == "很好\nhěn hǎo"


LONG_ZH = "我们今天晚上一起去地图里拍照，然后再去看看那个新做的房间，" * 6
LONG_JA = "今晩一緒にマップで写真を撮ってから、新しく作った部屋を見に行きましょう。" * 5


@pytest.mark.parametrize("zh,src,show", [
    (LONG_ZH, LONG_JA, True), (LONG_ZH, LONG_JA, False), ("好" * 200, "a" * 10, True),
    ("好的", "very long source " * 40, True),
])
def test_every_page_fits_and_nothing_is_lost(zh, src, show):
    messages = build_messages([(zh, src)], limit=140, show_source=show, romanize=to_pinyin)
    for message in messages:
        assert len(message.text) <= 144 and line_count(message.text) <= 9, message.text
    pairs = [pair for message in messages for pair in message.pairs]
    assert "".join(t for t, _s in pairs) == zh.strip()
    if show:
        assert "".join(s for _t, s in pairs).replace(" ", "") == src.strip().replace(" ", "")
    for message in messages:
        for translated, _s in message.pairs:
            if translated:
                roman = to_pinyin(translated)
                assert roman.rstrip(".") in message.text


def test_many_short_lines_respect_the_line_limit():
    pairs = [("好", "a")] * 12
    messages = build_messages(pairs, romanize=to_pinyin)
    assert all(line_count(m.text) <= 9 for m in messages)
    _kept, grew = merge_bubble(pairs[:3], pairs[:1], romanize=to_pinyin, max_pairs=0)
    assert grew is False


def _engine(**kw):
    from lcsay.engine import Engine
    from lcsay.settings import Settings

    settings = Settings(**kw)
    settings.osc_enabled = False
    return Engine(lambda: settings), settings


def test_clipboard_and_speaker_window_carry_pinyin():
    engine, settings = _engine(target_lang="zh", pinyin_enabled=True, clipboard_mode="both",
                               speaker_target_lang="zh", speaker_pinyin_enabled=True)
    assert engine.clipboard_payload([("很好", "いい")]) == "很好\nhěn hǎo\n(いい)"
    settings.clipboard_mode = "translation"
    assert engine.clipboard_payload([("很好", "いい")]) == "很好\nhěn hǎo"
    got: list = []
    engine.router.register("speaker", lambda text, meta=None: got.append((text, meta)))
    engine._send_chatbox("很好", 0.0, channel="speaker", src="いい")
    engine._send_chatbox("很好", 0.0, channel="ocr", src="いい")
    assert got == [("很好", {"channel": "speaker", "src": "いい", "roman": "hěn hǎo"})]


def test_mic_bubble_goes_out_with_three_lines():
    from lcsay.incr import IncrementalTranslator

    cfg = SimpleNamespace(pinyin_enabled=True, target_lang="zh", pinyin_overrides="",
                          show_source=True, chunk_limit=140, batch_sentences=3,
                          separator="nl", merge_below_chars=50, page_max=10, page_dwell_s=0,
                          min_interval_s=0)
    sent: list = []
    incr = IncrementalTranslator(lambda *_a: None, lambda: cfg,
                                 send=lambda text, gap, channel="mic": sent.append(text))
    incr._emit_pairs([("很好", "いい", {}, "mic")])
    incr._emit_pairs([("很好", "いい", {}, "mic")])
    assert sent == ["很好\nhěn hǎo\n(いい)", "很好\nhěn hǎo\n(いい)\n很好\nhěn hǎo\n(いい)"]


def test_self_test_exercises_pinyin_and_traditional_data(capsys):
    """打包漏带词典时，依赖能 import 也照样不能用：自检要真转一次。"""
    from lcsay.cli import _check_chinese_tools

    assert _check_chinese_tools() is True
    out = capsys.readouterr().out
    assert "pīnyīn" in out and "軟體" in out
