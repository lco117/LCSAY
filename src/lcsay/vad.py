"""基于 Silero VAD v4 (ONNX) 的流式语音切段器。

设计要点：
- 内置 `assets/silero_vad_v4.onnx`，不依赖外部安装（Handy 那份同一文件）。
- 带迟滞的双阈值判定（起始阈值高于结束阈值），避免在噪声边缘反复开关。
- 段落结束条件是「连续静音达到 min_silence_ms」，因此一句话说完后约这么久
  才出结果，这是端到端延迟的固定组成部分。

v4 的 ONNX 接口是 (input[1,512], sr, h[2,1,64], c[2,1,64]) → (prob, h, c)；
v5 换成了单一 state 张量，两者不兼容，所以这里锁定 v4。
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from .paths import asset_path

SAMPLE_RATE = 16000
BLOCK_SAMPLES = 512  # Silero VAD v4 在 16 kHz 下的固定窗口长度
MODEL_NAME = "silero_vad_v4.onnx"


@dataclass
class VadConfig:
    start_threshold: float = 0.5      # 判定「开始说话」的概率阈值
    end_threshold: float = 0.35       # 迟滞：低于该值才可能判定静音
    min_speech_ms: int = 250          # 段内至少这么多语音帧才认定为有效语句
    min_silence_ms: int = 600         # 连续静音达到该时长则收尾（决定出字延迟）
    pad_ms: int = 120                 # 段首尾各留一点余量
    max_speech_s: float = 12.0        # 单段硬上限


@dataclass
class Segment:
    """一段已完成语音。audio 为 16 kHz 单声道 float32。"""

    audio: np.ndarray
    start_sample: int
    end_sample: int
    reason: str  # "silence" | "max_len" | "flush"

    @property
    def duration(self) -> float:
        return len(self.audio) / SAMPLE_RATE


def default_model_path() -> Path:
    return asset_path(MODEL_NAME)


class SileroVadModel:
    """Silero VAD v4 的 ONNX 封装：每次喂 512 个采样点，返回语音概率。"""

    def __init__(self, model_path: str | Path, sample_rate: int = SAMPLE_RATE) -> None:
        if sample_rate != SAMPLE_RATE:
            raise ValueError("Silero VAD v4 在此封装下仅支持 16 kHz")
        import onnxruntime as ort

        # 模型很小、每 32 ms 跑一次：一个线程就够。默认会按核数开一池自旋等活的线程
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(str(model_path), options,
                                             providers=["CPUExecutionProvider"])
        self._sr = np.array(sample_rate, dtype=np.int64)
        self.reset()

    def reset(self) -> None:
        self._h = np.zeros((2, 1, 64), dtype=np.float32)
        self._c = np.zeros((2, 1, 64), dtype=np.float32)

    def probability(self, block: np.ndarray) -> float:
        """block 必须是长度 512 的 float32，取值范围 -1..1。"""
        if block.shape[0] != BLOCK_SAMPLES:
            raise ValueError(f"block 长度必须为 {BLOCK_SAMPLES}，收到 {block.shape[0]}")
        x = block.reshape(1, -1).astype(np.float32)
        out, hn, cn = self._session.run(
            None, {"input": x, "sr": self._sr, "h": self._h, "c": self._c}
        )
        self._h, self._c = hn, cn
        return float(out[0][0])


class Vad(Protocol):
    """能判断一小块里有没有人声的东西：模型本身，或者 `VadReader`。"""

    def reset(self) -> None: ...

    def probability(self, block: np.ndarray) -> float: ...


class SharedVad:
    """同一路声音只判一遍「有没有人声」，切句、量方位、认人几处共用结果。

    采集线程先 `hear`，别处拿到同样内容的一块时 `recall` 就有答案，不用各跑一遍模型。
    按内容对，不按时间：各处的缓冲起点不同，但都是整块整块切的。
    """

    #: 记住最近这么多块（一块 32 毫秒，约两分钟）：定稿后认人要回头查整句
    KEEP = 4000

    def __init__(self, model: Vad) -> None:
        self._model = model
        self._known: OrderedDict[int, float] = OrderedDict()
        self._lock = threading.Lock()
        self._silent = False

    def hear(self, block: np.ndarray) -> float:
        """采集线程按顺序喂；返回人声概率。"""
        if not block.any():                 # 纯静音不用算；之后重新开口从头判
            if not self._silent:
                self._silent = True
                self._model.reset()
            return 0.0
        self._silent = False
        prob = self._model.probability(block)
        key = hash(block.tobytes())
        with self._lock:
            self._known[key] = prob
            if len(self._known) > self.KEEP:
                self._known.popitem(last=False)
        return prob

    def recall(self, block: np.ndarray) -> float | None:
        """这一块判过就给结果，没判过返回 None。"""
        if not block.any():
            return 0.0
        key = hash(block.tobytes())
        with self._lock:
            return self._known.get(key)


class VadReader:
    """接口同 `SileroVadModel`：先查 `SharedVad`，查不到（麦克风的话、切歪了的块）才自己算。"""

    def __init__(self, shared: SharedVad) -> None:
        self._shared = shared
        self._own: SileroVadModel | None = None

    def reset(self) -> None:
        if self._own is not None:
            self._own.reset()

    def probability(self, block: np.ndarray) -> float:
        block = np.ascontiguousarray(block, dtype=np.float32)
        known = self._shared.recall(block)
        if known is not None:
            return known
        if self._own is None:
            self._own = SileroVadModel(default_model_path())
        return self._own.probability(block)


class StreamSegmenter:
    """把连续的 16 kHz 音频块转换成「一句一句」的 Segment。

    用法：
        seg = StreamSegmenter(vad_model)
        for chunk in audio_chunks:
            for segment in seg.feed(chunk):
                ...  # segment.audio 送去 ASR
        for segment in seg.flush():
            ...
    """

    def __init__(self, vad: Vad, config: VadConfig | None = None) -> None:
        self._vad = vad
        self.cfg = config or VadConfig()
        self._buf = np.zeros(0, dtype=np.float32)      # 尚未被 VAD 消费的残留样本
        self._pre = np.zeros(0, dtype=np.float32)      # 触发前保留的 pad 长度音频
        self._active: list[np.ndarray] = []            # 当前段已累积的音频块
        self._pos = 0                                  # 全局已消费采样点数
        self._seg_start = 0
        self._speech_seen = False
        self._silence_run = 0.0                        # 已连续静音毫秒
        self.speech_ms = 0.0                           # 当前段累计语音毫秒
        self._min_sil_samples = int(self.cfg.pad_ms * SAMPLE_RATE / 1000)
        self.reset()

    def reset(self) -> None:
        self._vad.reset()
        self._buf = np.zeros(0, dtype=np.float32)
        self._pre = np.zeros(0, dtype=np.float32)
        self._active = []
        self._pos = 0
        self._seg_start = 0
        self._speech_seen = False
        self._silence_run = 0.0
        self.speech_ms = 0.0

    def _close(self, reason: str) -> Segment | None:
        if not self._active:
            self._speech_seen = False
            self.speech_ms = 0.0
            return None
        audio = np.concatenate(self._active)
        seg = Segment(audio=audio, start_sample=self._seg_start,
                      end_sample=self._pos, reason=reason)
        self._active = []
        self._pre = np.zeros(0, dtype=np.float32)
        self._speech_seen = False
        self.speech_ms = 0.0
        self._silence_run = 0.0
        return seg

    def feed(self, chunk: np.ndarray) -> list[Segment]:
        cfg = self.cfg
        out: list[Segment] = []
        self._buf = np.concatenate([self._buf, chunk.astype(np.float32, copy=False)])
        block_ms = BLOCK_SAMPLES * 1000.0 / SAMPLE_RATE
        while len(self._buf) >= BLOCK_SAMPLES:
            block = self._buf[:BLOCK_SAMPLES]
            self._buf = self._buf[BLOCK_SAMPLES:]
            self._pos += BLOCK_SAMPLES
            prob = self._vad.probability(block)

            if not self._active:
                # 未在段内：滚动保留 pad 长度的音频，用于补齐段首
                self._pre = np.concatenate([self._pre, block])[-self._min_sil_samples:]
                if prob >= cfg.start_threshold:
                    self._speech_seen = True
                    self._seg_start = self._pos - len(self._pre)
                    self._active = [self._pre.copy(), block]
                    self.speech_ms = block_ms
                    self._silence_run = 0.0
                continue

            self._active.append(block)
            if prob >= cfg.end_threshold:
                self.speech_ms += block_ms
                self._silence_run = 0.0
            else:
                self._silence_run += block_ms

            # 1) 静音收尾
            if self._silence_run >= cfg.min_silence_ms and self.speech_ms >= cfg.min_speech_ms:
                seg = self._close("silence")
                if seg is not None:
                    out.append(seg)
                continue

            # 2) 超长强制切
            if len(self._active) * block_ms >= cfg.max_speech_s * 1000:
                seg = self._close("max_len")
                if seg is not None:
                    out.append(seg)
        return out

    def flush(self) -> list[Segment]:
        """录音结束时调用，把未收尾的段吐出来。"""
        out: list[Segment] = []
        if self._active:
            seg = self._close("flush")
            if seg is not None:
                out.append(seg)
        return out


def speech_span(
    vad: Vad,
    pcm: np.ndarray,
    start_threshold: float = 0.5,
    pad_ms: int = 120,
    min_speech_ms: float = 0.0,
) -> tuple[int, int] | None:
    """有人说话的那一段从哪儿到哪儿（采样位置，前后留一点余量）。

    没人说话、或加起来不到 `min_speech_ms` 时返回 None。
    """
    x = np.asarray(pcm, dtype=np.float32).reshape(-1)
    vad.reset()
    voiced = [i for i in range(x.size // BLOCK_SAMPLES)
              if vad.probability(x[i * BLOCK_SAMPLES:(i + 1) * BLOCK_SAMPLES]) >= start_threshold]
    if not voiced or len(voiced) * BLOCK_SAMPLES * 1000.0 / SAMPLE_RATE < min_speech_ms:
        return None
    # 留白取整块：裁完以后每一块的内容不变，`SharedVad` 里还查得到
    pad = -(-int(pad_ms * SAMPLE_RATE / 1000) // BLOCK_SAMPLES) * BLOCK_SAMPLES
    return (max(0, voiced[0] * BLOCK_SAMPLES - pad),
            min(x.size, (voiced[-1] + 1) * BLOCK_SAMPLES + pad))


def trim_silence(
    vad: Vad,
    pcm: np.ndarray,
    start_threshold: float = 0.5,
    pad_ms: int = 120,
) -> np.ndarray:
    """裁掉首尾静音，保留中间全部内容；一点人声都没有就原样返回。

    手动定界的录音（按热键说话）不需要切段，但首尾往往各有一段空白，
    整段送 ASR 会让模型多想一会儿，所以先按 VAD 概率定位有效区间。
    中间不做任何切割，避免把一句话拆散。
    """
    x = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if x.size < BLOCK_SAMPLES * 2:
        return x
    span = speech_span(vad, x, start_threshold, pad_ms)
    return x if span is None else x[span[0]:span[1]]
