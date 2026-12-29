"""当语音输入法用：我说的字一定下来，就把原文粘贴到正在打字的窗口，不等一句说完。

识别每隔一小会儿把这一句从头再听一遍，接连两遍都一样的字算定下来了，先贴（`follow`）；
说完再把剩下的补上（`put`）。贴出去的字收不回来：识别后来改了前面的字，就从最像的地方
接着往后贴，不去动已经贴了的（别人的窗口里，删错字比多一个错字糟得多）。

一句话的头几个字贴进了哪个窗口，剩下的也只贴进那里：说到一半切到别的窗口，剩下的先留着，切回来
再补。切走后又说了新的一句，就贴进新窗口，上一句剩下的不要了。

粘贴要等（剪贴板写完到能粘有一小段延迟，按着 Ctrl / Alt / Shift 时还得等松手），所以放在
单独的线程里按顺序做，不拖慢识别。等的时候又来了字，就合成一次贴出去。
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections.abc import Callable, Iterable
from typing import NamedTuple

from . import outputs

log = logging.getLogger("dictation")

#: 按住说话的热键带 Ctrl / Alt / Shift / Win 时，隔这么久看一次松开了没有
RELEASE_POLL_S = 0.03
#: 一句的最后几个字和句号是接连来的：等这么一小会儿，合成一次贴
GATHER_S = 0.06
#: 按下 Ctrl+V 后至少隔这么久才换剪贴板：反应慢的窗口这时才去读，换早了它会把后一截贴两遍
APART_S = 0.35
#: 剩下的字在等切回原来的窗口：隔这么久看一次切回来没有
AWAY_POLL_S = 0.1
#: 切走这么久还没回来，剩下的字就不贴了：过了很久才回去，突然冒出半句旧话更吓人
AWAY_KEEP_S = 60.0
#: 句子之间、词之间不用空格的文字：汉字、假名、全角标点
_CJK = "\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef"
_NO_SPACE = re.compile(f"[{_CJK}]")
#: 比对时的一个「字」：汉字、假名一个算一个，外文一个单词算一个
_WORD = re.compile(rf"(?:(?![{_CJK}])[^\W_])+(?:['’](?:(?![{_CJK}])[^\W_])+)*|[^\W_]")
#: 结尾这一串可能是只听到一半的外文单词、数字、网址
_OPEN_WORD = re.compile(rf"(?:(?![{_CJK}])[\w'’.,:/@%+-])+$")
#: 两个外文字母、数字直接挨着：中间得空一格
_GLUED = re.compile(rf"(?:(?![{_CJK}])[^\W_]){{2}}")


def spaced(text: str) -> str:
    """英文、韩文这类句子末尾补一个空格，下一句贴上来才不会粘在一起。"""
    text = text.strip()
    return text if not text or _NO_SPACE.search(text) else text + " "


def run_on(sentences: Iterable[str]) -> str:
    """几句话直接接成一段：中文、日文紧挨着，别的中间空一格。自己就占好几行的（带注音）另起一行。"""
    out = last = ""
    for text in (s.strip() for s in sentences):
        if not text:
            continue
        if out:
            out += ("\n" if "\n" in last + text else "" if _NO_SPACE.match(last[-1]) else " ")
        out += text
        last = text
    return out


def settled(stable: str) -> str:
    """定下来的字里能先贴的那些：句尾的标点还会变，外文单词可能才说了一半，都先留着。"""
    text = _OPEN_WORD.sub("", stable)
    words = list(_WORD.finditer(text))
    return text[:words[-1].end()] if words else ""


def rest_after(done: str, text: str) -> str:
    """`text` 里接在 `done` 后面的那一段。前面的字改过就按最像的位置接；标点、大小写不管。"""
    if text.startswith(done):
        return text[len(done):]
    old = [m.group().lower() for m in _WORD.finditer(done)]
    new = list(_WORD.finditer(text))
    # 编辑距离：row[j] 是 old 改成 new 的前 j 个字要动几处
    row = list(range(len(new) + 1))
    for i, word in enumerate(old, 1):
        corner, row[0] = row[0], i
        for j, match in enumerate(new, 1):
            corner, row[j] = row[j], min(corner + (word != match.group().lower()),
                                         row[j] + 1, row[j - 1] + 1)
    best = row.index(min(row))                  # 一样像时取靠前的：多贴一个字好过漏一个字
    rest = text[new[best - 1].end():] if best else text
    return f" {rest}" if _GLUED.match(done[-1:] + rest[:1]) else rest


class _Piece(NamedTuple):
    turn: int                                   # 第几句
    part: str                                   # 要贴的字
    sentence: str                               # 说完的整句；没说完时是空的


class Dictation:
    """要粘贴的字排队，一个线程按顺序贴。线程用到了才开。

    `enabled`：等着切回来时关掉了「边说边粘贴」，剩下的就不贴了。
    `pinned`：一句话说到一半切了窗口，剩下的等切回来再贴；关着就贴进当时正在用的窗口。
    `on_away`：开始等切回原来的窗口时报 True，不用等了报 False。
    """

    def __init__(self, delay_ms: Callable[[], int], enabled: Callable[[], bool] = lambda: True,
                 on_away: Callable[[bool], None] = lambda _away: None,
                 pinned: Callable[[], bool] = lambda: True) -> None:
        self._delay_ms = delay_ms
        self._enabled = enabled
        self._on_away = on_away
        self._pinned = pinned
        self._queue: queue.Queue[_Piece] = queue.Queue()
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._done = ""                         # 这一句里已经贴出去的
        self._before = ""                       # 从中间切开的一长句：前半截（字都已经贴出去了）
        self._turn = 0
        self._pasted_at = float("-inf")
        # 下面三个只在粘贴线程里用：说到一半的那句贴进了哪个窗口（0 = 没有）、是第几句、在不在等
        self._home = 0
        self._home_turn = 0
        self._away = False

    def follow(self, stable: str) -> None:
        """这一句还没说完：定下来的字先贴。"""
        ready = settled(stable)
        with self._lock:
            # 识别改了主意时，定下来的那段会先缩短：等它重新长过已经贴的再接着贴
            if len(_WORD.findall(ready)) <= len(_WORD.findall(self._done)):
                return
            part = rest_after(self._done, ready)
            self._done = ready
            turn = self._turn
        self._send(_Piece(turn, part, ""))

    def put(self, text: str, more: bool = False) -> None:
        """一句说完了：把还没贴的补上。

        `more`：说得太长从中间切开的，这是前半截。切之前可能连后半截开头的几个字也贴出去了，
        记着那几个字，后半截从它们后面接着贴，不再贴一遍；两截当一句，还贴进同一个窗口。
        """
        text = spaced(text)
        with self._lock:
            ahead = rest_after(text.strip(), self._done).strip() if more and text else ""
            if _WORD.search(ahead):
                self._done, self._before = ahead, self._before + text
                return
            done, self._done = self._done, ""
            whole, self._before = self._before + text, ""
            turn = self._turn
            self._turn += 1
        if text:
            self._send(_Piece(turn, rest_after(done, text), whole))

    def forget(self) -> None:
        """重新开始录音：上一句贴到哪儿不用再记着。"""
        with self._lock:
            self._done = self._before = ""
            self._turn += 1

    def _send(self, piece: _Piece) -> None:
        if self._closed.is_set() or not (piece.part or piece.sentence):
            return
        self._queue.put(piece)
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="dictation", daemon=True)
                self._thread.start()

    def close(self) -> None:
        self._closed.set()
        self._queue.put(_Piece(0, "", ""))      # 叫醒正在等的线程

    def _run(self) -> None:
        left: list[_Piece] = []                 # 上次没贴、要和后面的一起贴的
        keep_until = 0.0
        while not self._closed.is_set():
            try:
                items = [self._queue.get(timeout=AWAY_POLL_S if self._away else None)]
            except queue.Empty:
                items = []
                if time.monotonic() >= keep_until or not self._enabled():
                    left, self._home = [], 0
                    self._set_away(False)
                    log.info("没切回原来的窗口，剩下的字不贴了")
                    continue
                if self._pinned() and outputs.foreground_window() != self._home:
                    continue
            pause = max(GATHER_S, self._pasted_at + APART_S - time.monotonic())
            if self._closed.wait(pause) or not self._wait_release():
                return
            while not self._queue.empty():
                items.append(self._queue.get())
            if items:
                keep_until = time.monotonic() + AWAY_KEEP_S
            try:
                left = self._paste(left + items)
            except Exception as exc:  # noqa: BLE001 - 贴不出去不能让后面的句子也没了
                left = []
                log.warning("粘贴失败：%s", exc)
            self._set_away(self._waiting(left))

    def _set_away(self, away: bool) -> None:
        if away != self._away:
            self._away = away
            self._on_away(away)

    def _wait_release(self) -> bool:
        """等 Ctrl / Alt / Shift / Win 都松开；中途关掉返回 False。"""
        while outputs.held_modifier():
            if self._closed.wait(RELEASE_POLL_S):
                return False
        return not self._closed.is_set()

    def _waiting(self, pieces: list[_Piece]) -> bool:
        """里面有没有只能贴回原来那个窗口的字。"""
        return bool(self._home) and any(p.turn == self._home_turn and p.part.strip()
                                        for p in pieces)

    def _paste(self, pieces: list[_Piece]) -> list[_Piece]:
        """贴出去；返回还不能贴、要和后面的一起贴的那部分。"""
        while True:
            front, mine = outputs.foreground_window(), outputs.foreground_is_mine()
            if not self._pinned():
                self._home = 0
            if self._home and front != self._home:
                newer = [p for p in pieces if p.turn != self._home_turn]
                # 只是点了一下 LCSAY：新的一句说完了才算不回去了
                if not any(p.sentence if mine else p.part.strip() for p in newer):
                    return pieces
                if self._waiting(pieces):
                    log.info("已经在别的窗口说新的一句，上一句剩下的不贴了")
                pieces, self._home = newer, 0
            if mine:                            # 焦点在自己窗口上：别往设置框里打字
                ended = {p.turn for p in pieces if p.sentence}
                if ended:
                    outputs.set_clipboard("".join(p.sentence for p in pieces).strip())
                return [p for p in pieces if p.turn not in ended]   # 没说完的切走后再贴
            text = "".join(p.part for p in pieces)
            if not text.strip():                # 只剩句尾的空格：和下一句一起贴
                return [p._replace(sentence="") for p in pieces]
            if outputs.paste_text(text, delay_ms=self._delay_ms(), window=front):
                break
            if outputs.foreground_window() != front:
                continue                        # 正要贴时切了窗口：重新看该贴到哪
            if not outputs.held_modifier():
                log.warning("这几个字没粘贴出去：剪贴板被别的程序占着，或者系统不让发按键")
                return []
            if not self._wait_release():        # 正要贴时又按住了 Ctrl / Alt / Shift：松手再贴
                return []
        last = pieces[-1]
        self._home, self._home_turn = (0 if last.sentence else front), last.turn
        self._pasted_at = time.monotonic()
        log.info("已粘贴 %d 字", len(text))
        return []
