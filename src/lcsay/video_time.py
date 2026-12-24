"""一段录像是从几点几分开始录的、有多长。只读文件头，不解码，不用装别的东西。

录像软件录完才停笔，所以「最后修改时间 − 时长」就是开录的时刻；文件的创建时间、文件名里的时间
拿来互相印证。文件被剪过、被别的软件重存过时这几样对不上，就按最可信的一样算，并说明是估的。
"""

from __future__ import annotations

import os
import re
import struct
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

SUFFIXES = (".mp4", ".mkv", ".mov", ".m4v", ".webm")
#: 几样时间差在这么多秒以内算对得上（录完收尾、文件名只精确到秒）
AGREE_S = 5.0
_EPOCH_1904 = 2082844800            # MP4 从 1904 年起算
_EPOCH_2001 = 978307200             # MKV 从 2001 年起算
_NAMED = re.compile(r"(20\d\d)\D?([01]\d)\D?([0-3]\d)\D{1,4}([0-2]\d)\D?([0-5]\d)\D?([0-5]\d)")


class VideoError(ValueError):
    """不认识这个文件，或者读不出时长。"""


@dataclass(frozen=True)
class Recording:
    path: Path
    start: float                    # 开录的时刻（时间戳）
    seconds: float
    sure: bool                      # False = 几样时间对不上，开始时刻是估的


# ---------- MP4 / MOV ----------
def _boxes(f: BinaryIO, start: int, stop: int) -> Iterator[tuple[bytes, int, int]]:
    """[start, stop) 里的一层盒子：(名字, 内容从哪开始, 到哪结束)。"""
    at = start
    while at + 8 <= stop:
        f.seek(at)
        head = f.read(16)
        if len(head) < 8:
            return
        size, name = struct.unpack(">I4s", head[:8])
        body = at + 8
        if size == 1 and len(head) == 16:
            size, body = struct.unpack(">Q", head[8:])[0], at + 16
        elif size == 0:
            size = stop - at
        if size < body - at:
            return
        yield name, body, min(stop, at + size)
        at += size


def _mp4(f: BinaryIO, size: int) -> tuple[float, float]:
    """(时长, 文件里写的录制时刻)；没有的是 0。"""
    seconds = made = 0.0
    for name, body, end in _boxes(f, 0, size):
        if name != b"moov":
            continue
        scale = 0
        for part, start, stop in _boxes(f, body, end):
            if part == b"mvhd":
                f.seek(start)
                data = f.read(32)
                if data[0] == 1:
                    born, _changed, scale, ticks = struct.unpack(">QQIQ", data[4:32])
                    endless = ticks == 2 ** 64 - 1
                else:
                    born, _changed, scale, ticks = struct.unpack(">IIII", data[4:20])
                    endless = ticks == 2 ** 32 - 1
                made = float(born - _EPOCH_1904) if born > _EPOCH_1904 else 0.0
                if scale and not endless:
                    seconds = max(seconds, ticks / scale)
            elif part == b"mvex" and scale:             # 边录边写的分段格式，总时长在这里
                for inner, at, _stop in _boxes(f, start, stop):
                    if inner == b"mehd":
                        f.seek(at)
                        data = f.read(12)
                        ticks = struct.unpack(*((">Q", data[4:12]) if data[0] == 1
                                                else (">I", data[4:8])))[0]
                        seconds = max(seconds, ticks / scale)
    return seconds, made


# ---------- MKV / WebM ----------
def _number(f: BinaryIO, keep_marker: bool) -> int | None:
    """EBML 的变长整数；长度没写（全 1）返回 -1，读到头返回 None。"""
    first = f.read(1)
    if not first or not first[0]:
        return None
    width = 9 - first[0].bit_length()
    rest = f.read(width - 1)
    if len(rest) < width - 1:
        return None
    value = int.from_bytes(first + rest, "big")
    if keep_marker:
        return value
    value &= (1 << (7 * width)) - 1
    return -1 if value == (1 << (7 * width)) - 1 else value


def _elements(f: BinaryIO, start: int, stop: int) -> Iterator[tuple[int, int, int]]:
    at = start
    while at < stop:
        f.seek(at)
        name, size = _number(f, True), _number(f, False)
        if name is None or size is None:
            return
        body = f.tell()
        end = stop if size < 0 else min(stop, body + size)
        yield name, body, end
        at = end


def _mkv(f: BinaryIO, size: int) -> tuple[float, float]:
    for name, body, end in _elements(f, 0, size):
        if name != 0x18538067:                          # Segment
            continue
        for part, start, stop in _elements(f, body, end):
            if part == 0x1F43B675:                      # 到画面数据了，信息段在它前面
                break
            if part != 0x1549A966:
                continue
            scale, ticks, made = 1_000_000, 0.0, 0.0
            for field, at, until in _elements(f, start, stop):
                f.seek(at)
                data = f.read(min(until - at, 64))
                if field == 0x2AD7B1:
                    scale = int.from_bytes(data, "big") or scale
                elif field == 0x4489 and len(data) in (4, 8):
                    ticks = float(struct.unpack(">f" if len(data) == 4 else ">d", data)[0])
                elif field == 0x4461 and len(data) == 8:
                    made = struct.unpack(">q", data)[0] / 1e9 + _EPOCH_2001
            return ticks * scale / 1e9, made
    return 0.0, 0.0


# ---------- 合在一起 ----------
def named_time(name: str) -> float:
    """文件名里的时间（OBS、NVIDIA、Xbox 录的都带）；没有返回 0。"""
    found = _NAMED.search(name)
    if not found:
        return 0.0
    year, month, day, hour, minute, second = map(int, found.groups())
    try:
        return time.mktime((year, month, day, hour, minute, second, 0, 0, -1))
    except (ValueError, OverflowError):
        return 0.0


def began(seconds: float, changed: float, born: float, named: float,
          inside: float) -> tuple[float, bool]:
    """(开录的时刻, 对不对得上)。四样分别是最后修改、创建、文件名、文件里写的时间，没有的是 0。"""
    start = changed - seconds
    if born and abs(born - start) <= AGREE_S:
        return born, True                   # 停笔前还要收尾，按创建时间算更准
    others = [t for t in (named, inside) if t]
    # 「保存最近几分钟」的录法，文件名写的是存盘的时刻
    if any(abs(t - start) <= AGREE_S or abs(t - changed) <= AGREE_S for t in others):
        return start, True
    return (others[0], False) if others else (start, False)


def probe(path: Path | str) -> Recording:
    """读一个录像文件。读不了、不认识时抛 `VideoError`。"""
    path = Path(path)
    try:
        stat = path.stat()
        with open(path, "rb") as f:
            head = f.read(12)
            if head[:4] == b"\x1a\x45\xdf\xa3":
                seconds, inside = _mkv(f, stat.st_size)
            elif head[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free"):
                seconds, inside = _mp4(f, stat.st_size)
            else:
                raise VideoError("不认识这种文件")
    except (OSError, struct.error, IndexError) as exc:
        raise VideoError(str(exc)) from exc
    if not 0 < seconds < 7 * 86400:
        raise VideoError("读不出这段录像有多长")
    born = float(getattr(stat, "st_birthtime", 0.0) or (stat.st_ctime if os.name == "nt" else 0.0))
    start, sure = began(seconds, stat.st_mtime, born, named_time(path.name), inside)
    return Recording(path, start, seconds, sure)
