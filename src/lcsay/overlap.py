"""一句话里是不是混了几个人的声音（插话、抢话）：定稿后在自己的线程里看一眼，是就发事件。

只用判断「此刻有几个人在说」的分段模型，不提取声纹、不存任何东西，所以和说话人识别
是两回事，不开它也能用。
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable

import numpy as np

from . import speaker_models
from .voiceprint import (
    RATE,
    SEG_STEP,
    SEG_WINDOW,
    is_aside,
    segment_classes,
    segmentation_session,
)

log = logging.getLogger("overlap")

#: 两个人的声音连着叠了这么久才算（短促的一声「嗯」不算）
MIN_OVERLAP_S = 0.4
#: 没叠着，但另一个人连着说了这么久：两个人的话并进了一句
MIN_OTHER_S = 0.6
#: 来不及看就丢旧的：标记晚了没有意义
MAX_WAITING = 4


def _longest_s(mask: np.ndarray) -> float:
    best = run = 0
    for on in mask:
        run = run + 1 if on else 0
        best = max(best, run)
    return best * SEG_STEP / RATE


def crowded(classes: np.ndarray) -> bool:
    """逐帧类别（0 静音，1～3 单人，4～6 重叠）→ 是不是混了几个人。"""
    if _longest_s(classes >= 4) >= MIN_OVERLAP_S:
        return True
    alone = sorted(_longest_s(classes == who) for who in (1, 2, 3))
    return alone[1] >= MIN_OTHER_S


def only_aside(classes: np.ndarray) -> bool:
    """一个人在说，别人只在旁边应了一两声（「哦哦」「啊啊」）：还是算一个人的话。"""
    said = sorted(float(np.isin(classes, who).sum()) * SEG_STEP / RATE
                  for who in ((1, 4, 5), (2, 4, 6), (3, 5, 6)))
    return is_aside(said[2], said[0] + said[1])


class OverlapWatch:
    """`emit(名字, 内容)`：发 `speaker_overlap`。模型没下载时什么都不做，下好了自动用上。"""

    def __init__(self, emit: Callable[[str, dict], None]) -> None:
        self._emit = emit
        self._jobs: queue.Queue = queue.Queue(maxsize=MAX_WAITING)
        self._thread: threading.Thread | None = None
        self._session = None
        self._broken = False

    def submit(self, audio: np.ndarray, src: str, line: int = 0) -> None:
        if self._broken or not len(audio) or not speaker_models.segmentation_installed():
            return
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="overlap", daemon=True)
            self._thread.start()
        job = (np.array(audio, dtype=np.float32), src, line)
        while True:
            try:
                self._jobs.put_nowait(job)
                return
            except queue.Full:
                try:
                    self._jobs.get_nowait()
                except queue.Empty:
                    pass

    def _run(self) -> None:
        while (job := self._jobs.get()) is not None:
            try:
                audio, src, line = job
                if self.check(audio)[1]:
                    self._emit("speaker_overlap", {"src": src, "line": line})
            except Exception as exc:  # noqa: BLE001 - 标不出来不能影响出字
                log.warning("判断是否多人说话失败，本次不再标：%s", exc)
                self._broken = True
                return

    def check(self, audio: np.ndarray) -> tuple[bool, bool]:
        """（有没有别人的声音, 算不算几个人在说）：旁边只应了一两声的，前面是真、后面是假。"""
        if self._session is None:
            self._session = segmentation_session(speaker_models.segmentation_path())
        mixed = [classes for at in range(0, len(audio), SEG_WINDOW)
                 if crowded(classes := segment_classes(self._session,
                                                       audio[at:at + SEG_WINDOW])[0])]
        return bool(mixed), not all(map(only_aside, mixed))

    def close(self) -> None:
        thread, self._thread = self._thread, None
        if thread is None:
            return
        while True:
            try:
                self._jobs.put_nowait(None)
                break
            except queue.Full:
                try:
                    self._jobs.get_nowait()
                except queue.Empty:
                    pass
        thread.join(timeout=2.0)
