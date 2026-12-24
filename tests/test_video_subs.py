"""给录像配字幕：开录时刻怎么定、句子怎么排成字幕条。"""

from __future__ import annotations

import os
import struct
from itertools import pairwise

import pytest

from lcsay.video_subs import BOTH, MIN_S, MINE, OLD_LAG_S, THEIRS, cues, to_srt, wrap
from lcsay.video_time import VideoError, began, named_time, probe


# ---------- 读时长 ----------
def box(name: bytes, body: bytes, big: bool = False) -> bytes:
    if big:
        return struct.pack(">I4sQ", 1, name, len(body) + 16) + body
    return struct.pack(">I4s", len(body) + 8, name) + body


def mvhd(ticks: int, scale: int = 1000, version: int = 0) -> bytes:
    layout = ">B3xQQIQ" if version else ">B3xIIII"
    return box(b"mvhd", struct.pack(layout, version, 0, 0, scale, ticks) + bytes(80))


def element(name: int, body: bytes, size: bytes | None = None) -> bytes:
    raw = name.to_bytes((name.bit_length() + 7) // 8, "big")
    return raw + (size or (0x4000 | len(body)).to_bytes(2, "big")) + body


FTYP = box(b"ftyp", b"isom" + bytes(8))
MEHD = box(b"mvex", box(b"mehd", struct.pack(">B3xI", 0, 42_500)))
INFO = element(0x1549A966, element(0x2AD7B1, (1_000_000).to_bytes(3, "big"))
               + element(0x4489, struct.pack(">d", 42_500.0)))
MKV = element(0x1A45DFA3, b"") + element(0x18538067, INFO, b"\x01" + b"\xff" * 7)


@pytest.mark.parametrize("data", [
    FTYP + box(b"moov", mvhd(42_500)) + box(b"mdat", bytes(64)),
    FTYP + box(b"mdat", bytes(64), big=True) + box(b"moov", mvhd(42_500, version=1)),
    FTYP + box(b"moov", mvhd(0) + MEHD),                        # 边录边写的分段格式
    MKV,
])
def test_length_is_read_from_the_header(tmp_path, data):
    path = tmp_path / "a.mp4"
    path.write_bytes(data)
    os.utime(path, (1_800_000_000, 1_800_000_000))
    found = probe(path)
    assert found.seconds == pytest.approx(42.5)
    assert found.start == pytest.approx(1_800_000_000 - 42.5)


@pytest.mark.parametrize("data", [
    b"", b"hello world, not a video", FTYP, FTYP + b"\x00\x00\x00\x01moov",
    FTYP + box(b"moov", mvhd(0))])
def test_files_without_a_length_are_refused(tmp_path, data):
    path = tmp_path / "a.mp4"
    path.write_bytes(data)
    with pytest.raises(VideoError):
        probe(path)


def test_when_the_recording_began():
    end = 1_800_000_000.0
    assert began(100, end, end - 100.4, 0, 0) == (end - 100.4, True)          # 刚录完的
    assert began(100, end, end + 9000, end - 101, 0) == (end - 100, True)      # 复制过
    assert began(100, end, 0, end - 1, 0) == (end - 100, True)      # 文件名写的是存盘的时刻
    assert began(100, end, 0, end - 7200, 0) == (end - 7200, False)            # 后来剪过
    assert began(100, end, 0, 0, end - 7200) == (end - 7200, False)
    assert began(100, end, 0, 0, 0) == (end - 100, False)


def test_time_in_the_file_name():
    same = {named_time(name) for name in (
        "LCSAY 2026-12-25 01-21-02.mp4", "VRChat 2026.12.25 - 01.21.02.03.DVR.mp4",
        "20261225_012102.mp4")}
    assert len(same) == 1 and same.pop() > 0
    assert named_time("my clip.mp4") == 0.0 == named_time("2026-12-25.mp4")


# ---------- 排字幕 ----------
def line(ts, src, dst="", seconds=2.0, channel="speaker", person=None):
    return {"ts": ts, "src": src, "dst": dst, "seconds": seconds, "channel": channel,
            "person": person}


def texts(lines, **kw):
    return [cue.text for cue in cues(lines, 100.0, 600.0, **kw)]


def test_my_language_comes_first_whoever_is_talking():
    lines = [line(110, "How are you?", "你好吗？"), line(120, "挺好的", "I'm fine", channel="mic")]
    assert texts(lines) == ["你好吗？\nHow are you?", "挺好的\nI'm fine"]
    assert texts(lines, show=MINE) == ["你好吗？", "挺好的"]
    assert texts(lines, show=THEIRS) == ["How are you?", "I'm fine"]
    assert texts([line(110, "Hm")], show=MINE) == ["Hm"]                 # 没翻出来的留原文
    assert texts([line(110, "你知道。", "你知道吗？")], show=BOTH) == ["你知道。"]


def test_lookalike_languages_keep_both_lines():
    for src, dst in (("La información es importante", "The information is important"),
                     ("東京大学の学生です", "是东京大学的学生"), ("Das ist gut", "That is good")):
        assert texts([line(110, src, dst)]) == [f"{dst}\n{src}"]
    assert texts([line(110, "OK!", "ok")]) == ["OK!"]


def test_names_are_put_in_front():
    lines = [line(110, "Hi there", "你好呀", person=3)]
    assert texts(lines, who=lambda one: "Alice" if one["person"] == 3 else "") == [
        "Alice：你好呀\nHi there"]


def test_a_long_speech_is_cut_at_sentence_ends():
    src = "First one here. Then the second one. And a third."
    found = cues([line(110, src, "这是第一句。然后是第二句。还有第三句。", 9.0)], 100.0, 600.0)
    assert [cue.text for cue in found] == ["这是第一句。\nFirst one here.",
                                           "然后是第二句。\nThen the second one.",
                                           "还有第三句。\nAnd a third."]
    assert found[0].start == 10.0 and 19.0 <= found[-1].stop <= 20.0
    assert [a.stop for a in found[:-1]] == [b.start for b in found[1:]]


def test_cues_never_overlap_and_are_never_too_short():
    lines = [line(110 + n * 0.3, f"word {n}", f"第{n}个", 3.0) for n in range(12)]
    found = cues(lines, 100.0, 600.0)
    for a, b in pairwise(found):
        assert a.stop <= b.start and a.stop - a.start >= 0.69
    assert sum(cue.text.count("第") for cue in found) == 12               # 并在一起，不丢句子
    assert max(cue.text.count("\n") for cue in found) <= 6


def test_only_what_falls_inside_the_recording():
    lines = [line(90, "too early"), line(99, "已经在说了", seconds=3.0), line(698, "最后一句"),
             line(705, "too late")]
    found = cues(lines, 100.0, 600.0)
    assert [cue.text for cue in found] == ["已经在说了", "最后一句"]
    assert found[0].start == 0.0 and found[-1].stop <= 600.0


def test_lines_from_older_versions_and_nudging():
    (old,) = cues([line(110, "一二三")], 100.0, 600.0, dated_since=200.0)
    assert old.start == 10.0 - OLD_LAG_S
    (typed,) = cues([line(110, "一二三", seconds=0.0)], 100.0, 600.0, dated_since=200.0, nudge=1.5)
    assert typed.start == 11.5 and typed.stop - typed.start >= MIN_S      # 打字发的没有声音，不用挪


def test_wrapping_and_srt():
    assert wrap("一" * 30) == "一" * 26 + "\n" + "一" * 4
    assert wrap("一" * 26 + "。") == "一" * 26 + "。"                      # 标点不放在行首
    assert max(map(len, wrap("some words " * 12).split("\n"))) <= 52
    assert to_srt(cues([line(110, "Hi", "你好")], 100.0, 600.0)).startswith(
        "1\n00:00:10,000 --> 00:00:12,600\n你好\nHi\n")
