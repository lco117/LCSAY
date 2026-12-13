"""手动修正已经发出去的那条气泡：改的时候不停刷到 chatbox，让它一直挂着。

只动这一条的显示：识别和翻译照常跑，新结果在发布那一头排队，等改完另起一条。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

log = logging.getLogger("bubble_edit")

MIN_GAP_S = 1.5           # 两次刷新最少隔这么久（VRChat 刷太快会吞）
KEEPALIVE_S = 8.0         # 没改动也重发一次，气泡不会淡掉
IDLE_S = 60.0             # 这么久没动键盘就自动收尾，别让后面的话一直排着
TICK_S = 0.1


class BubbleEdit:
    """`send(text)` 在本类自己的线程里调；`done(text, timed_out)` 在最后一次发送之后。

    `text` 是空串表示清掉气泡（删光了字）。
    """

    def __init__(self, original: str, send: Callable[[str], None],
                 done: Callable[[str, bool], None], min_gap: float = MIN_GAP_S,
                 keepalive: float = KEEPALIVE_S, idle: float = IDLE_S) -> None:
        self.original = self.text = original
        self._send, self._done = send, done
        self.min_gap, self.keepalive, self.idle = min_gap, keepalive, idle
        self._final: str | None = None
        self._on_screen = bool(original.strip())
        self._finished = threading.Event()
        self._touched = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="bubble-edit", daemon=True)
        self._thread.start()

    @property
    def active(self) -> bool:
        return not self._finished.is_set()

    def update(self, text: str) -> None:
        self.text = text
        self._touched = time.monotonic()

    def finish(self, text: str | None) -> None:
        """`text` 为 None 表示放弃修改，换回原来的内容。"""
        if not self._finished.is_set():
            self._final = self.original if text is None else text
            self._finished.set()

    def join(self, timeout: float) -> None:
        self._thread.join(timeout)

    def _push(self, text: str) -> None:
        filled = bool(text.strip())
        if not filled and not self._on_screen:
            return                              # 本来就是空的，不用再清
        self._on_screen = filled
        try:
            self._send(text)
        except Exception as exc:  # noqa: BLE001
            log.warning("刷新气泡失败：%s", exc)

    def _run(self) -> None:
        sent, at = self.original, time.monotonic()
        self._push(sent)                        # 一开始就续上显示时间
        timed_out = False
        while not self._finished.wait(TICK_S):
            now = time.monotonic()
            if now - self._touched >= self.idle:
                timed_out = True
                self.finish(self.text)
                break
            text = self.text
            if (text != sent and now - at >= self.min_gap) or now - at >= self.keepalive:
                self._push(text)
                sent, at = text, time.monotonic()
        final = self._final if self._final is not None else self.original
        self._push(final)
        self._done(final, timed_out)
