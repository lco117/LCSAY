"""识别队列：优先级插队、队列上限丢弃、同类先进先出。"""
from __future__ import annotations

import threading
import time

import numpy as np

from lcsay.asr_queue import AsrQueue


class FakeAsr:
    """记录解码顺序的假识别器；可以卡住不返回，用来观察排队行为。"""

    def __init__(self, gate: threading.Event | None = None):
        self.order: list[int] = []          # 按 pcm 的首个采样值标识任务
        self.gate = gate
        self.started = threading.Event()

    def transcribe(self, pcm):
        self.started.set()
        if self.gate is not None:
            self.gate.wait(timeout=2.0)

        class R:
            text = f"T{int(pcm[0])}"
            language = None
            audio_seconds = len(pcm) / 16000.0
            infer_seconds = 0.01

        self.order.append(int(pcm[0]))
        return R()


def audio(tag: int, size: int = 1024) -> np.ndarray:
    return np.full(size, float(tag), dtype=np.float32)


def drain(queue: AsrQueue, timeout: float = 2.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        snap = queue.snapshot()
        if snap["pending"] == 0 and not snap["busy"]:
            return
        time.sleep(0.02)


def test_mic_overtakes_speaker():
    gate = threading.Event()
    asr = FakeAsr(gate)
    got: list[str] = []
    queue = AsrQueue(asr, lambda ch, job, res: got.append(ch))
    queue.start()
    try:
        queue.submit("speaker", audio(1))     # 先占住工作线程
        assert asr.started.wait(1.0)
        queue.submit("speaker", audio(2))
        queue.submit("mic", audio(3))         # 后到但优先级更高
        gate.set()                            # 放行第一块
        drain(queue)
    finally:
        queue.stop()
    # 第 1 项在跑；之后 mic(3) 必须排在 speaker(2) 前面
    assert asr.order == [1, 3, 2]
    assert got == ["speaker", "mic", "speaker"]


def test_same_channel_is_fifo():
    asr = FakeAsr()
    queue = AsrQueue(asr, lambda ch, job, res: None)
    queue.start()
    try:
        for tag in (1, 2, 3):
            queue.submit("speaker", audio(tag))
        drain(queue)
    finally:
        queue.stop()
    assert asr.order == [1, 2, 3]


def test_queue_cap_drops_oldest_low_priority():
    gate = threading.Event()
    asr = FakeAsr(gate)
    queue = AsrQueue(asr, lambda ch, job, res: None, max_pending=2)
    queue.start()
    try:
        queue.submit("speaker", audio(1))
        assert asr.started.wait(1.0)
        queue.submit("speaker", audio(2))
        queue.submit("speaker", audio(3))
        queue.submit("speaker", audio(4))    # 队列满：丢掉最旧的 speaker(2)
        snap = queue.snapshot()
        assert snap["pending"] == 2
        assert snap["dropped"] == 1
        gate.set()
        drain(queue)
    finally:
        queue.stop()
    assert asr.order == [1, 3, 4]


def test_low_priority_never_evicts_high_priority():
    gate = threading.Event()
    asr = FakeAsr(gate)
    queue = AsrQueue(asr, lambda ch, job, res: None, max_pending=2)
    queue.start()
    try:
        queue.submit("speaker", audio(1))    # 占住线程
        assert asr.started.wait(1.0)
        queue.submit("mic", audio(2))
        queue.submit("mic", audio(3))
        assert queue.submit("speaker", audio(4)) is False   # 挤不掉 mic
        assert queue.snapshot()["pending"] == 2
        gate.set()
        drain(queue)
    finally:
        queue.stop()
    assert asr.order == [1, 2, 3]


def test_empty_audio_is_ignored():
    asr = FakeAsr()
    queue = AsrQueue(asr, lambda ch, job, res: None)
    assert queue.submit("mic", None) is False
    assert queue.submit("mic", np.zeros(0, dtype=np.float32)) is False
    assert queue.snapshot()["pending"] == 0


def test_stop_clears_pending():
    gate = threading.Event()
    asr = FakeAsr(gate)
    queue = AsrQueue(asr, lambda ch, job, res: None)
    queue.start()
    queue.submit("speaker", audio(1))
    assert asr.started.wait(1.0)
    queue.submit("speaker", audio(2))
    queue.stop(wait=False)
    assert queue.snapshot()["pending"] == 0
    gate.set()
    time.sleep(0.1)
    assert queue.running is False
