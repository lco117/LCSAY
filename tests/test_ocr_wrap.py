"""图像识别：一句话折成的几行要拼回一句，菜单项和另起的句子不拼。

框的尺寸取自真模型在合成图上的输出（框高约为字号的一半）。
"""

from __future__ import annotations

from lcsay.ocr import Box, join_wrapped


def _line(left: int, top: int, width: int, height: int, text: str):
    return Box(left, top, left + width, top + height), text


def test_centered_bubble_is_one_sentence():
    lines = [_line(51, 43, 316, 14, "自駒をドンピシャで4つ色塗りエ"),
             _line(99, 77, 217, 14, "リアにもっていけばかち")]
    assert join_wrapped(lines) == ["自駒をドンピシャで4つ色塗りエリアにもっていけばかち"]


def test_latin_wrap_keeps_a_space():
    lines = [_line(46, 45, 457, 14, "I was thinking we could go to the new"),
             _line(68, 80, 414, 13, "world together tonight")]
    assert join_wrapped(lines) == [
        "I was thinking we could go to the new world together tonight"]


def test_three_wrapped_lines():
    lines = [_line(40, 40, 300, 14, "あ"), _line(40, 74, 300, 14, "い"),
             _line(40, 108, 90, 14, "う")]
    assert join_wrapped(lines) == ["あいう"]


def test_short_menu_items_stay_apart():
    lines = [_line(48, 43, 130, 14, "Start Game"), _line(68, 76, 91, 15, "Options"),
             _line(90, 109, 46, 16, "Quit")]
    assert join_wrapped(lines) == ["Start Game", "Options", "Quit"]


def test_sentence_end_starts_a_new_one():
    for ending in ("よろしく。", "「いいよ！」"):
        lines = [_line(47, 44, 251, 13, ending), _line(65, 76, 221, 15, "つぎ")]
        assert join_wrapped(lines) == [ending, "つぎ"]


def test_far_apart_or_unaligned_or_other_size_stay_apart():
    first = _line(40, 40, 300, 14, "上の行")
    for second in (_line(40, 110, 280, 14, "下"),      # 行距大
                   _line(200, 74, 200, 14, "下"),      # 左边和中线都对不上
                   _line(40, 74, 280, 30, "下")):      # 字号不同
        assert join_wrapped([first, second]) == ["上の行", "下"]
