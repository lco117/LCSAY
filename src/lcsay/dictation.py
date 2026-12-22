"""当语音输入法用：我说完一句，就把原文粘贴到正在打字的窗口。

粘贴要等（剪贴板写完到能粘有一小段延迟，按住说话时还得等手松开），所以放在单独的
线程里按顺序做，不拖慢识别。等的时候又说完了几句，就合成一次贴出去。
"""

from __future__ import annotations

import logging
import queue
import re
import threading
from collections.abc import Callable

from . import outputs

log = logging.getLogger("dictation")

#: 按住说话的热键带 Ctrl / Alt / Shift / Win 时，隔这么久看一次松开了没有
RELEASE_POLL_S = 0.03
#: 句子之间不用空格的文字：汉字、假名、全角标点
_NO_SPACE = re.compile("[\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")


def spaced(text: str) -> str:
    """英文、韩文这类句子末尾补一个空格，下一句贴上来才不会粘在一起。"""
    text = text.strip()
    return text if not text or _NO_SPACE.search(text) else text + " "


class Dictation:
    """要粘贴的句子排队，一个线程按顺序贴。线程用到了才开。"""

    def __init__(self, delay_ms: Callable[[], int]) -> None:
        self._delay_ms = delay_ms
        self._queue: queue.Queue[str] = queue.Queue()
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def put(self, text: str) -> None:
        if self._closed.is_set() or not text.strip():
            return
        self._queue.put(spaced(text))
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="dictation", daemon=True)
                self._thread.start()

    def close(self) -> None:
        self._closed.set()
        self._queue.put("")                     # 叫醒正在等的线程

    def _run(self) -> None:
        while not self._closed.is_set():
            text = self._queue.get()
            if not self._wait_release():
                return
            while not self._queue.empty():
                text += self._queue.get()
            try:
                self._paste(text)
            except Exception as exc:  # noqa: BLE001 - 贴不出去不能让后面的句子也没了
                log.warning("粘贴失败：%s", exc)

    def _wait_release(self) -> bool:
        """等 Ctrl / Alt / Shift / Win 都松开；中途关掉返回 False。"""
        while outputs.held_modifier():
            if self._closed.wait(RELEASE_POLL_S):
                return False
        return not self._closed.is_set()

    def _paste(self, text: str) -> None:
        if outputs.foreground_is_mine():        # 焦点在自己窗口上：别往设置框里打字
            outputs.set_clipboard(text.strip())
        elif outputs.paste_text(text, delay_ms=self._delay_ms()):
            log.info("已粘贴一句（%d 字）", len(text))
        else:
            log.warning("这一句没粘贴出去：剪贴板被别的程序占着，或者系统不让发按键")
