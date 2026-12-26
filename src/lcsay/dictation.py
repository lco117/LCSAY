"""当语音输入法用：我说的字一定下来，就把原文粘贴到正在打字的窗口，不等一句说完。

使用原生流的 committed 或滚动识别的稳定前缀，先贴（`follow`）；
说完再把剩下的补上（`put`）。贴出去的字收不回来：识别后来改了前面的字，就从最像的地方
接着往后贴，不去动已经贴了的（别人的窗口里，删错字比多一个错字糟得多）。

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
from itertools import groupby

from . import outputs

log = logging.getLogger("dictation")

#: 按住说话的热键带 Ctrl / Alt / Shift / Win 时，隔这么久看一次松开了没有
RELEASE_POLL_S = 0.03
#: 一句的最后几个字和句号是接连来的：等这么一小会儿，合成一次贴
GATHER_S = 0.06
#: 按下 Ctrl+V 后至少隔这么久才换剪贴板：反应慢的窗口这时才去读，换早了它会把后一截贴两遍
APART_S = 0.35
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


class _Destination:
    """切走时等待，取消或在其他窗口开始录音时作废旧队列。"""

    def __init__(self) -> None:
        self.window = outputs.foreground_window()
        self.cancelled = threading.Event()

    def ready(self) -> bool:
        return (not self.cancelled.is_set() and bool(self.window)
                and outputs.foreground_window() == self.window)


class Dictation:
    """要粘贴的字排队，一个线程按顺序贴。线程用到了才开。"""

    def __init__(self, delay_ms: Callable[[], int]) -> None:
        self._delay_ms = delay_ms
        #: (要贴的字, 说完的整句)：没说完时后一项是空的
        self._queue: queue.Queue[tuple[str, str, _Destination | None]] = queue.Queue()
        self._target: _Destination | None = None
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._done = ""                         # 这一句里已经贴出去的
        self._pasted_at = float("-inf")

    def follow(self, stable: str) -> None:
        """这一句还没说完：定下来的字先贴。"""
        ready = settled(stable)
        with self._lock:
            # 识别改了主意时，定下来的那段会先缩短：等它重新长过已经贴的再接着贴
            if len(_WORD.findall(ready)) <= len(_WORD.findall(self._done)):
                return
            part = rest_after(self._done, ready)
            self._done = ready
        self._send(part, "")

    def put(self, text: str) -> None:
        """一句说完了：把还没贴的补上。"""
        text = spaced(text)
        with self._lock:
            done, self._done = self._done, ""
        if text:
            self._send(rest_after(done, text), text)

    def forget(self) -> None:
        """取消录音或停用听写时，丢弃原生流中尚未粘贴的内容。"""
        with self._lock:
            self._done = ""
            if self._target is not None:
                self._target.cancelled.set()
                self._target = None

    def reset_sentence(self) -> None:
        """空定稿或流出错时清除本句进度，仍向原来的窗口听写。"""
        with self._lock:
            self._done = ""

    def guard_window(self, *, new_recording: bool = False) -> None:
        """在采集开始时绑定窗口，不能等到识别线程准备粘贴时再取焦点。"""
        with self._lock:
            if new_recording:
                self._done = ""
                # 在同一个窗口连续按下说话键时，保留上次松手后还在排队的句尾。
                if self._target is not None and not self._target.ready():
                    self._target.cancelled.set()
                    self._target = None
            if self._target is None:
                self._target = _Destination()

    def _send(self, part: str, sentence: str) -> None:
        if self._closed.is_set() or not (part or sentence):
            return
        with self._lock:
            self._queue.put((part, sentence, self._target))
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="dictation", daemon=True)
                self._thread.start()

    def close(self) -> None:
        self._closed.set()
        self.forget()
        self._queue.put(("", "", None))         # 叫醒正在等的线程

    def _run(self) -> None:
        text = ""                               # 上次没贴、要和后面的一起贴的
        previous = None
        while not self._closed.is_set():
            items = [self._queue.get()]
            pause = max(GATHER_S, self._pasted_at + APART_S - time.monotonic())
            if self._closed.wait(pause) or not self._wait_release():
                return
            while not self._queue.empty():
                items.append(self._queue.get())
            for target, group in groupby(items, key=lambda item: item[2]):
                if target is not previous:
                    text, previous = "", target
                batch = list(group)
                text += "".join(item[0] for item in batch)
                try:
                    text = self._paste(text, "".join(item[1] for item in batch), target)
                except Exception as exc:  # noqa: BLE001 - 贴不出去不能让后面的句子也没了
                    text = ""
                    log.warning("粘贴失败：%s", exc)

    def _wait_release(self) -> bool:
        """等 Ctrl / Alt / Shift / Win 都松开；中途关掉返回 False。"""
        while outputs.held_modifier():
            if self._closed.wait(RELEASE_POLL_S):
                return False
        return not self._closed.is_set()

    def _paste(self, text: str, sentence: str, target: _Destination | None = None) -> str:
        """贴出去；返回还不能贴、要和后面的一起贴的那部分。"""
        if target is not None and not self._await_target(target):
            return ""
        if outputs.foreground_is_mine():        # 焦点在自己窗口上：别往设置框里打字
            if not sentence:
                return text                     # 话没说完，切到别的窗口再贴
            outputs.set_clipboard(sentence.strip())
            return ""
        if not text.strip():
            return text                         # 只剩句尾的空格：和下一句一起贴
        guard = {"can_paste": target.ready} if target is not None else {}
        while not outputs.paste_text(text, delay_ms=self._delay_ms(), **guard):
            if target is not None and not target.ready():
                if not self._await_target(target):
                    return ""
                continue
            if not outputs.held_modifier():
                log.warning("这几个字没粘贴出去：剪贴板被别的程序占着，或者系统不让发按键")
                return ""
            if not self._wait_release():        # 正要贴时又按住了 Ctrl / Alt / Shift：松手再贴
                return ""
        self._pasted_at = time.monotonic()
        log.info("已粘贴 %d 字", len(text))
        return ""

    def _await_target(self, target: _Destination) -> bool:
        if not target.window:
            return False
        while not target.ready():
            if target.cancelled.is_set() or self._closed.wait(0.1):
                return False
        return not self._closed.is_set()
