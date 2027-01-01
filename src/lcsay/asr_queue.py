"""识别队列：两条通道共用一个模型会话，按通道优先级串行解码。

为什么是"一个会话 + 一个工作线程"而不是两条独立流水线：

1. transcribe.cpp 的 session 不是线程安全的（`asr.py` 里已经写明）。
2. 实测两个会话在 Vulkan 上仍然排队（wall 0.33 秒 vs 单个 0.164 秒），
   在 CPU 上几乎完全串行（overlap 只有 20%）。既然物理上串行，
   两个会话只是多占一份计算缓冲区。
3. 语音产生的速率远低于解码能力：VAD 要求句尾静音 450~600 毫秒，
   一路连续说话每秒最多 1~1.5 句，而四秒音频在 Vulkan 上只要 0.14 秒。
   单队列占用率常年在 15% 以下，"排队"这件事在真实对话里基本不会发生。

插队的语义（用户确认过）：正在执行的那一次识别**不会被打断** ——
推理调用是阻塞且不可中断的，强行打断会让会话停在不确定状态。
所以"插队"= 队列重排 + 丢弃还没开始的低优先级项，最坏等待 = 一次识别剩余时间。

队列长度上限默认 4，超了丢"最旧的、优先级最低的"那一项：游戏对话的字幕
晚三秒到达已经没有意义，把它留在队里只会拖慢后面所有项。
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

import numpy as np

from .asr import on_channel

log = logging.getLogger("asr_queue")

#: 通道优先级。数字小的先被处理。
CHANNEL_PRIORITY = {"mic": 0, "speaker": 1, "ocr": 2}

DEFAULT_MAX_PENDING = 4


@dataclass
class Job:
    """一段待识别的音频。"""

    channel: str
    pcm: np.ndarray
    priority: int = 0
    seq: int = 0
    meta: dict = field(default_factory=dict)
    at: float = field(default_factory=time.time)        # 什么时候切好送来的


class AsrQueue:
    """按优先级取任务的单工作线程。`on_text(channel, job, result)` 在调用线程里跑。"""

    def __init__(self, asr, on_text, max_pending: int = DEFAULT_MAX_PENDING,
                 priorities: dict[str, int] | None = None) -> None:
        self._asr = asr
        self._on_text = on_text
        self._prio = dict(priorities or CHANNEL_PRIORITY)
        self.max_pending = max(1, int(max_pending))
        self._pending: list[Job] = []
        self._cv = threading.Condition()
        self._stop = False
        self._thread: threading.Thread | None = None
        self._seq = 0
        self._busy = False
        self.processed = 0
        self.dropped = 0
        self.failed = 0
        self.last_ms = 0.0
        self.last_wait_ms = 0.0
        self.last_channel = ""

    # ---------- 生命周期 ----------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop = False
        self._thread = threading.Thread(target=self._worker, name="asr-worker", daemon=True)
        self._thread.start()

    def stop(self, wait: bool = True) -> None:
        with self._cv:
            self._stop = True
            self._pending.clear()
            self._cv.notify_all()
        if wait and self._thread is not None:
            self._thread.join(timeout=3.0)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ---------- 投递 ----------
    def submit(self, channel: str, pcm, meta: dict | None = None) -> bool:
        """把一段音频放进队列。返回 False 表示被丢弃（队列满 / 空音频）。"""
        arr = np.asarray(pcm, dtype=np.float32).reshape(-1) if pcm is not None else None
        if arr is None or arr.size == 0:
            return False
        prio = self._prio.get(channel, max(self._prio.values(), default=0) + 1)
        with self._cv:
            if self._stop:
                return False
            if len(self._pending) >= self.max_pending:
                if not self._evict_locked(prio):
                    self.dropped += 1
                    return False
                self.dropped += 1
            self._seq += 1
            job = Job(channel=channel, pcm=arr, priority=prio, seq=self._seq,
                      meta=dict(meta or {}))
            self._insert_locked(job)
            self._cv.notify()
            return True

    def _insert_locked(self, job: Job) -> None:
        """同优先级 FIFO，高优先级插到所有低优先级之前。"""
        for index, queued in enumerate(self._pending):
            if queued.priority > job.priority:
                self._pending.insert(index, job)
                return
        self._pending.append(job)

    def _evict_locked(self, incoming_priority: int) -> bool:
        """腾一个位置：丢最旧的、优先级最低的一项。

        只有新来的不比其他项更差时才腾 —— 让一路低优先级任务把正在排队的
        高优先级任务挤掉，会让麦克风的话丢失，那是最不能接受的一种丢失。
        """
        worst_index = 0
        for index, queued in enumerate(self._pending):
            # 严格大于才替换：优先级并列时停在最靠前的那一项（最旧），
            # 于是"丢最旧的、优先级最低的"这句话在并列时也成立。
            if queued.priority > self._pending[worst_index].priority:
                worst_index = index
        worst = self._pending[worst_index]
        if worst.priority < incoming_priority:
            return False
        self._pending.pop(worst_index)
        return True

    # ---------- 工作线程 ----------
    def _take_locked(self) -> Job | None:
        while not self._stop and not self._pending:
            self._cv.wait(timeout=0.2)
        if self._stop:
            return None
        self._busy = True               # 和出队同一把锁：中间不能出现「既没排队也不忙」
        return self._pending.pop(0)

    def _worker(self) -> None:
        while True:
            with self._cv:
                job = self._take_locked()
            if job is None:
                return
            try:
                self._run(job)
            finally:
                # 结果交出去（回调返回）之后才算空闲：收尾方靠它判断能不能关翻译队列
                with self._cv:
                    self._busy = False

    def _run(self, job: Job) -> None:
        asr = self._asr
        if asr is None:
            return
        began = time.time()
        try:
            result = on_channel(asr, job.channel).transcribe(job.pcm)
        except Exception as exc:  # noqa: BLE001
            self.failed += 1
            log.info("识别失败（%s）：%s", job.channel, exc)
            return
        elapsed = (time.time() - began) * 1000.0
        with self._cv:
            self.processed += 1
            self.last_ms = elapsed
            self.last_channel = job.channel
        if self._on_text is not None:
            try:
                self._on_text(job.channel, job, result)
            except Exception as exc:  # noqa: BLE001
                log.info("识别回调失败（%s）：%s", job.channel, exc)

    # ---------- 观测 ----------
    def snapshot(self) -> dict:
        with self._cv:
            pending = len(self._pending)
            busy = self._busy
            queued = [(j.channel, j.priority) for j in self._pending]
        return {
            "pending": pending,
            "busy": busy,
            "processed": self.processed,
            "dropped": self.dropped,
            "failed": self.failed,
            "last_ms": round(self.last_ms),
            "last_channel": self.last_channel,
            "queued": queued,
        }
