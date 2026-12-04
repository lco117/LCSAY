"""Qwen3-ASR 的「伪流式」封装：滚动窗口重解码，边说边出字。

为什么需要这一层（实测，transcribe.cpp 0.4.2 + Qwen3-ASR-0.6B-Q8_0）：
  * `model.capabilities.supports_streaming == False`
  * `session.stream()` 直接抛 `NotImplementedByModel`
  * `transcript_prefix` 也不支持，没法把已识别文本当续接上下文
所以「边说边出」只能靠：把「当前这一句还没说完的音频」每 step_ms 整段重识别一次，
再用「相邻两次结果的最长公共前缀」区分「已经稳定」和「还在猜」的部分。
稳定部分给 UI 当正式字幕，不稳定部分当浅色预览 —— 即 Whisper-Streaming 那套。

对外接口：
    asr = RollingStreamASR(Qwen3ASR(gguf, backend="vulkan"))
    asr.on_partial = lambda stable, tentative: ...
    asr.on_final   = lambda text: ...            # 一句结束（静音达标或窗口溢出）
    asr.start(); asr.feed(chunk); asr.stop()

线程模型：feed() 只入队，绝不阻塞采集回调；解码在内部工作线程里按 step_ms 节流。
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass

import numpy as np

from .vad import SAMPLE_RATE

# 一窗里至少要有这么多毫秒的人声才值得解码/定稿。250 ms ≈ 三四个字的音量，
# 比一声咳嗽/键盘声长，又短于 min_decode_ms（400 ms）要求的窗口长度，不会误伤
# 正常说话的开头。
MIN_VOICED_MS = 250.0


def longest_common_prefix(a: str, b: str) -> str:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return a[:i]


@dataclass
class RollingConfig:
    step_ms: int = 400            # 重解码节奏（vulkan 3 s 窗口约 106 ms，占空比 ~35%）
    max_window_s: float = 5.0     # 单句上限：一直说不停时到这么多秒强制定稿
    min_decode_ms: float = 400.0  # 音频不足就不解码（太短模型会乱猜）
    min_silence_ms: float = 300.0 # 静音到这么久就定稿
    silence_rms: float = 0.006    # 静音判定阈值
    live: bool = True             # False 时不启线程，测试/manual 用 poll() 驱动


class RollingStreamASR:
    def __init__(self, asr, config: RollingConfig | None = None) -> None:
        self._asr = asr
        self.cfg = config or RollingConfig()

        self.on_partial = None   # (stable: str, tentative: str)
        self.on_final = None     # (text: str)

        self._q: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        self._ring: list[np.ndarray] = []
        self._ring_samples = 0
        self._silence_run_ms = 0.0
        self._hyp = ""
        self._prev = ""
        # 一次停顿只提交一次：否则静音期间每块都触发整段解码，worker 会落后，
        # 音频堆在队列里，解出来的永远是碎片
        self._silence_done = False
        # 本窗累计的「人声」时长。模型对纯静音会幻觉出「嗯。」「Mm.」，所以定稿
        # 和解码都要看这个：一点人声都没有、或者只有一声咳嗽（< MIN_VOICED_MS），
        # 这一窗直接丢掉，不进 ASR、更不进翻译队列。
        self._voiced_ms = 0.0
        self._unheard = False     # 上次解码之后又进了人声
        self._since_pass = 0
        self.last_infer_ms = 0.0
        #: 最近一句定稿对应的整段音频（`on_final` 回调里读）
        self.final_audio = np.zeros(0, dtype=np.float32)
        self.passes = 0
        self.forced_final = 0     # 窗口溢出强制定稿次数（长句会踩到，可观测）
        self.skipped = 0          # 抢不到会话锁而跳过的轮数（正式识别优先）
        self.infer_total = 0.0

    # ---------- 生命周期 ----------
    def start(self) -> None:
        if not self.cfg.live:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._worker, name="rolling-asr", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._q.put(None)
        if self._thread is not None:
            self._thread.join(timeout=30.0)      # 它可能正在等会话做定稿解码
            self._thread = None
        # 停下那一刻还排在队里的音频也要算进最后一句
        while True:
            try:
                item = self._q.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                self._push(item)
                self._silence_commit()
        if self._unheard and self._voiced_ms >= MIN_VOICED_MS:
            self._decode_now(final=True)
        self._finalize()

    def feed(self, pcm: np.ndarray) -> None:
        """采集回调里调用：只入队 + 极轻的统计，不做解码。"""
        self._q.put(np.ascontiguousarray(pcm, dtype=np.float32).reshape(-1))

    # ---------- 手动驱动（测试 / 离线回放用） ----------
    def feed_sync(self, chunk: np.ndarray) -> None:
        self._push(chunk)

    def should_pass(self) -> bool:
        step_samples = self.cfg.step_ms * SAMPLE_RATE / 1000.0
        return self._since_pass >= step_samples

    def poll(self, chunk: np.ndarray | None = None) -> None:
        if chunk is not None:
            self._push(chunk)
        if self._silence_commit():
            return
        if self.should_pass():
            self._pass()

    # ---------- 内部 ----------
    def _push(self, chunk: np.ndarray) -> None:
        if chunk.size == 0:
            return
        self._ring.append(chunk)
        self._ring_samples += chunk.size
        self._since_pass += chunk.size
        rms = float(np.sqrt(np.mean(chunk.astype(np.float64) ** 2)))
        dur_ms = chunk.size / SAMPLE_RATE * 1000.0
        if rms < self.cfg.silence_rms:
            self._silence_run_ms += dur_ms
        else:
            self._silence_run_ms = 0.0
            self._silence_done = False      # 又有声音了，下一次停顿可以再提交
            self._voiced_ms += dur_ms
            self._unheard = True

    def _audio(self) -> np.ndarray:
        if not self._ring:
            return np.zeros(0, dtype=np.float32)
        return self._ring[0] if len(self._ring) == 1 else np.concatenate(self._ring)

    def _clear(self) -> None:
        self._ring = []
        self._ring_samples = 0
        self._since_pass = 0
        self._silence_run_ms = 0.0
        self._hyp = ""
        self._prev = ""
        self._silence_done = False
        self._voiced_ms = 0.0
        self._unheard = False

    def _worker(self) -> None:
        step = self.cfg.step_ms / 1000.0
        next_at = time.monotonic() + step
        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=0.05)
            except queue.Empty:
                item = ...
            if item is None:
                break
            if item is not ...:
                self._push(item)
                if self._silence_commit():
                    next_at = time.monotonic() + step
                    continue
            if time.monotonic() < next_at:
                continue
            self._since_pass = 0
            self._pass()
            # 计时点在解码**之后**：解码一旦比 step 还慢，在解码前算出来的 next_at
            # 已经过期，worker 会背靠背解码、中间只塞进一块音频，解出来永远是碎片
            next_at = time.monotonic() + step

    def _decode_now(self, final: bool = False) -> bool:
        """把当前窗口整段识别一次，更新 _hyp 并推 partial。返回是否拿到文本。

        预览轮次抢不到会话就跳过；定稿前的最后一次（`final`）必须等到，否则
        发出去的是旧假设（残句），甚至整句没有。
        """
        if not final and self._ring_samples / SAMPLE_RATE * 1000.0 < self.cfg.min_decode_ms:
            return False
        window = self._audio()
        t0 = time.time()
        try:
            probe = getattr(self._asr, "try_transcribe", None)
            if callable(probe) and not (final and hasattr(self._asr, "transcribe")):
                got = probe(window)
                if got is None:
                    self.skipped += 1
                    return False
                text = (got.text or "").strip()
            else:
                text = (self._asr.transcribe(window).text or "").strip()
        except Exception:  # noqa: BLE001
            return False
        self.last_infer_ms = (time.time() - t0) * 1000.0
        self.infer_total += self.last_infer_ms / 1000.0
        self.passes += 1
        self._unheard = False
        if not text:
            return False
        stable = longest_common_prefix(self._prev, text) if self._prev else ""
        self._prev = text
        self._hyp = text
        if self.on_partial is not None:
            self.on_partial(stable, text[len(stable):])
        return True

    def _silence_commit(self) -> bool:
        """静音达标 → 定稿。

        **必须先补一次解码**：静音是每块查的，而解码每 step 一次，
        直接提交会发出一个 step 之前的旧假设（会发成残句）。
        """
        if self._silence_run_ms < self.cfg.min_silence_ms or self._silence_done:
            return False
        if self._voiced_ms < MIN_VOICED_MS:
            # 这一窗从头到尾没人说话（或只有一声杂音）：清掉，不送解码。
            # 不清的话静音会一直攒、每满足一次阈值就解一次纯静音 —— 那正是
            # 「什么都没说却一直出『嗯。』」的来源。
            self._clear()
            return True
        if self._hyp or self._ring_samples >= int(self.cfg.min_decode_ms * SAMPLE_RATE / 1000):
            self._decode_now(final=True)
        self._silence_done = True
        self._finalize()
        return True

    def _pass(self) -> None:
        if self._silence_commit():
            return
        if self._voiced_ms < MIN_VOICED_MS:
            # 还没听到人声：不解码（省算力、也避免半句幻觉），但窗口不能无限长
            if self._ring_samples > self.cfg.max_window_s * SAMPLE_RATE:
                self._clear()
            return
        if self._ring_samples / SAMPLE_RATE * 1000.0 < self.cfg.min_decode_ms:
            return
        # 硬上限：一句超过 max_window_s 还没安静 —— 先解出最新音频再定稿重开
        if self._ring_samples > self.cfg.max_window_s * SAMPLE_RATE:
            self.forced_final += 1
            self._decode_now(final=True)
            self._finalize()
            return
        self._since_pass = 0
        self._decode_now()

    def _finalize(self) -> None:
        """把当前这句落地并清空窗口（静音达标 / 窗口溢出 / stop 都走这里）。"""
        text = self._hyp.strip()
        if text and self.on_final is not None:
            self.final_audio = self._audio()
            self.on_final(text)
        self._clear()

    @property
    def hypothesis(self) -> str:
        return self._hyp


def build_rolling(asr, **kw) -> RollingStreamASR:
    return RollingStreamASR(asr, RollingConfig(**kw) if kw else None)
