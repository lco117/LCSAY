"""看 VRChat 画面里的名牌，认出「正在说话的是谁」。

混音的左右声像说明声音在画面的哪个方向，每个人头上又有名牌。对方说话时隔一会儿截一张
VRChat 窗口，把声音方向附近的文字读出来，和房间名单（VRChat 日志，见 `vrchat_log.py`）
里的名字对，再按离声音方向多近打分。一句话里截到的几张一起投票，拿不准就不标。

只有名单没有位置会乱认，只有位置没有名单会把世界里的招牌也认成人，所以两个都要。

局限：
- 声像分不出前后。人在你背后说话时，画面正中间恰好有别人就会认错；
- 名牌关掉了、被挡住、太远太小时读不到，就不标；
- 几个人同时说话，声像是最响那个的；
- VR 里看的是桌面上的镜像窗口，和头显里的视角不完全一样。

截图只在内存里用一下，不存盘、不上传。
"""

from __future__ import annotations

import difflib
import logging
import math
import threading
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

log = logging.getLogger("vision.name")

GAME = "VRChat.exe"
#: VRChat 桌面默认竖直视野（度），水平视野按窗口宽高比算（16:9 约 91°）
VERTICAL_FOV = 60.0
#: 声像 ±1 对应的方位角（度）：等功率声像里 ±1 是正左 / 正右
PAN_TO_DEG = 90.0
#: 只看声音方向左右各这么宽的一条（占画面宽度）：又快，小字也看得清
STRIP = 0.24
#: 名牌离声音方向多远就掉分（高斯的宽度，占画面宽度）
SIGMA = 0.12
#: 名字相似度下限（OCR 会读错字）
MIN_MATCH = 0.7
#: 平均每张图至少拿到这么多分，并且是第二名的这么多倍才认
MIN_SCORE, MARGIN = 0.4, 1.6
#: 开口这么久后截第一张；之后至少隔这么久，识别慢的机器隔得更久；一句最多截几张
FIRST_S, EVERY_S, REST, MAX_SHOTS = 0.2, 0.8, 4.0, 6


@dataclass(frozen=True)
class Tag:
    """画面里读到的一块文字：中心横坐标（0..1，相对画面宽度）与内容。"""

    x: float
    text: str


def pan_to_x(pan: float, aspect: float = 16 / 9) -> float | None:
    """声像 → 画面横向位置（0..1）。声音在视野之外返回 None。"""
    azimuth = max(-1.0, min(1.0, pan)) * PAN_TO_DEG
    half = math.tan(math.radians(VERTICAL_FOV / 2)) * aspect
    if abs(azimuth) >= math.degrees(math.atan(half)):
        return None
    return 0.5 + 0.5 * math.tan(math.radians(azimuth)) / half


def _norm(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(ch for ch in folded if ch.isalnum())


def similarity(seen: str, name: str) -> float:
    """读到的文字和名单里的名字有多像（0..1）。"""
    a, b = _norm(seen), _norm(name)
    if not a or not b:
        # 名字全是符号：只认原样
        return 1.0 if seen.strip() and seen.strip() == name.strip() else 0.0
    if a == b:
        return 1.0
    if min(len(a), len(b)) < 3:
        return 0.0                              # 一两个字的名字差一个字就是别人
    ratio = difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
    # 只读到一截，或者前后粘了图标、等级：占到大半才算，「the」不能认成「TheFox」
    if (a in b or b in a) and min(len(a), len(b)) >= 0.6 * max(len(a), len(b)):
        ratio = max(ratio, 0.85)
    return ratio


def score_names(tags: Sequence[Tag], roster: Sequence[str], want_x: float) -> dict[str, float]:
    """这一张图里，名单上的人各得几分：名字越像、离声音方向越近越高。"""
    out: dict[str, float] = {}
    for tag in tags:
        near = math.exp(-((tag.x - want_x) / SIGMA) ** 2)
        if near < 0.02:
            continue
        pieces = {tag.text, *tag.text.split()}
        rated = [(max(similarity(p, name) for p in pieces), name) for name in roster]
        best = max(rated, default=(0.0, ""))
        if best[0] < MIN_MATCH:
            continue
        for like, name in rated:                # 一块文字像两个人的名字（一字之差）就都给分
            if like >= MIN_MATCH and like >= best[0] - 0.05:
                out[name] = max(out.get(name, 0.0), like * near)
    return out


def tags_from_pieces(pieces: Sequence, left: int, width: int) -> list[Tag]:
    """识别出的小块文字 → 带横向位置的标签。`left` 是裁剪的起点，`width` 是整幅画面的宽。

    名字里有空格时会被拆成两块，挨着的两块再合起来多试一次。
    """
    tags = [Tag((left + (box.left + box.right) / 2) / width, text) for box, text in pieces if text]
    for box, text in pieces:
        for other, tail in pieces:
            gap = other.left - box.right
            if (text and tail and 0 <= gap <= 1.2 * box.height
                    and abs(other.top - box.top) <= box.height // 2):
                tags.append(Tag((left + (box.left + other.right) / 2) / width, f"{text} {tail}"))
    return tags


def grab_game() -> np.ndarray | None:
    """VRChat 窗口现在的画面；没开、最小化、抓不到返回 None。"""
    from .audio_process import find_pid
    from .screen import grab_window, window_of

    pid = find_pid(GAME)
    hwnd = window_of(pid) if pid is not None else None
    return grab_window(hwnd) if hwnd is not None else None


@dataclass
class _Sentence:
    """一句话里截到的几张图加起来的分。"""

    began: float | None = None
    shots: int = 0
    scores: dict[str, float] = field(default_factory=dict)
    closed: tuple[int, str] | None = None       # 说完了：（句号, 原文）

    def winner(self) -> str:
        ranked = sorted(self.scores.items(), key=lambda item: -item[1])
        if not ranked:
            return ""
        second = ranked[1][1] if len(ranked) > 1 else 0.0
        name, total = ranked[0]
        return name if total >= MIN_SCORE * self.shots and total >= MARGIN * second else ""


class NameWatch:
    """对方说话时隔一会儿看一眼名牌。`hear` 由采集线程一直喊，重活都在后台线程里。

    `emit` 收到 `speaker_name_guess`：说话中途的猜测 `final` 为假；说完给一次最终结果，
    名字为空表示拿不准。
    """

    def __init__(self, engine: Callable[[], Any], roster: Callable[[], Sequence[str]],
                 emit: Callable[[str, dict], None],
                 grab: Callable[[], np.ndarray | None] = grab_game,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._engine, self._roster, self._emit = engine, roster, emit
        self._grab, self._clock = grab, clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._now = _Sentence()
            self._working: _Sentence | None = None
            self._next = 0.0
            self._pan = 0.0

    def hear(self, pan: float) -> None:
        """这会儿有人在说话，声音在 `pan` 方向。"""
        with self._lock:
            now, sentence = self._clock(), self._now
            self._pan = pan
            if sentence.began is None:
                sentence.began = now
            if (self._working is not None or now < self._next
                    or now - sentence.began < FIRST_S or sentence.shots >= MAX_SHOTS
                    or (sentence.shots >= 2 and sentence.winner())):
                return
            self._working = sentence
        threading.Thread(target=self._look, args=(sentence,), name="name-tags",
                         daemon=True).start()

    def finish(self, line: int, src: str) -> None:
        """一句说完。还有一张没认完就等它，认完再给结果。"""
        with self._lock:
            sentence, self._now = self._now, _Sentence()
            sentence.closed = (line, src)
            waiting = self._working is sentence
        if not waiting:
            self._report(sentence)

    def _look(self, sentence: _Sentence) -> None:
        began = self._clock()
        found: dict[str, float] | None = None
        try:
            found = self._read()
        except Exception as exc:  # noqa: BLE001
            log.info("认名牌失败：%s", exc)
        with self._lock:
            if self._working is not sentence:
                return                          # 中途停了通道
            self._working = None
            now = self._clock()
            self._next = max(began + EVERY_S, now + REST * (now - began))
            if found is not None:
                sentence.shots += 1
                for name, score in found.items():
                    sentence.scores[name] = sentence.scores.get(name, 0.0) + score
        self._report(sentence)

    def _report(self, sentence: _Sentence) -> None:
        if not sentence.shots:
            return
        name = sentence.winner()
        if sentence.closed is None:
            if name:
                self._emit("speaker_name_guess", {"name": name, "line": 0, "src": "",
                                                  "final": False})
            return
        line, src = sentence.closed
        self._emit("speaker_name_guess", {"name": name, "line": line, "src": src, "final": True})

    def _read(self) -> dict[str, float] | None:
        """看一眼：各人得分。没法看（不在房间、没有窗口、声音在画面外）返回 None。"""
        roster = [name for name in self._roster() if name]
        if not roster:
            return None
        engine = self._engine()
        frame = self._grab() if engine is not None else None
        if engine is None or frame is None:
            return None
        height, width = frame.shape[:2]
        want = pan_to_x(self._pan, width / height)
        if want is None:
            return None
        left, right = max(0, int((want - STRIP) * width)), min(width, int((want + STRIP) * width))
        result = engine.recognize(np.ascontiguousarray(frame[:, left:right]))
        return score_names(tags_from_pieces(result.pieces, left, width), roster, want)
