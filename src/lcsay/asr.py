"""Qwen3-ASR 推理封装（transcribe.cpp 的 Python 绑定）。

模型与 Handy 用的是同一个 GGUF，不需要转换：
  handy-computer/Qwen3-ASR-0.6B-gguf → Qwen3-ASR-0.6B-Q8_0.gguf（约 811 MiB）

实测（RTX 3060 Laptop / i7，6.86 秒中文音频）：
  backend="cpu"     加载 0.68 s，稳态 RTF 0.248（约 4 倍实时）
  backend="vulkan"  加载 2.87 s，稳态 RTF 0.033（约 30 倍实时），常驻显存约 805 MiB

Qwen3-ASR 在 transcribe.cpp 里不支持流式、VAD、翻译和时间戳，
所以调用方式必然是「先由 VAD 切出完整语句，再整段送入模型」。
「边说边出」由 stream_asr.py 的滚动窗口重解码模拟。

热词表走 `session.run(vocabulary=[...])`：Qwen3-ASR 的 capabilities 里
vocabulary=True（context_prompt 也 True，但那条是「短语境」，本模块不用）。
实测同一段中文音频：裸跑把「小绫」听成「小玲」、「桐谷和人」听成「同古何人」，
给 4 条 vocabulary 后两句全对，且没有把词表里不存在的词硬塞进字幕。
代价是 prefill：CPU 后端每多 1 条约 +45 ms，vulkan 后端几乎不涨。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import numpy as np

from .vad import SAMPLE_RATE


@dataclass
class AsrResult:
    text: str
    language: str | None
    audio_seconds: float
    infer_seconds: float

    @property
    def rtf(self) -> float:
        return self.infer_seconds / self.audio_seconds if self.audio_seconds else 0.0


class Qwen3ASR:
    """常驻进程内的 ASR 会话。

    backend="cpu" 时不占用显存，适合与游戏同时运行；
    backend="vulkan" 延迟更低，但会和游戏争用同一块 GPU 与约 805 MiB 显存。
    """

    def __init__(self, gguf_path: str, backend: str = "cpu",
                 hotwords: list[str] | None = None) -> None:
        import transcribe_cpp

        self.gguf_path = str(gguf_path)
        self.backend = backend
        t0 = time.time()
        self._model = transcribe_cpp.Model(self.gguf_path, backend=backend)
        self._session = self._model.session()
        self.load_seconds = time.time() - t0
        # 词表能力探一次：换模型后不支持时 C 层只 warning + 忽略，
        # 不探的话界面会一直显示「已启用热词」而实际什么都没发生。
        try:
            self.supports_vocabulary = bool(self._model.supports("vocabulary"))
        except Exception:  # noqa: BLE001
            self.supports_vocabulary = False
        self._vocabulary: tuple[str, ...] = ()
        self._vocab_lock = threading.Lock()
        self.set_hotwords(hotwords)
        self._warmed_up = False
        # 实时字幕与正式识别共用同一个会话：transcribe.cpp 的 session 不是线程安全的，
        # 用这把锁把解码串起来；抢不到锁的那一轮字幕直接跳过（宁可少一次预览）。
        self._lock = threading.Lock()

    # ---------- 热词表 ----------
    def set_hotwords(self, terms) -> int:
        """换一份热词表；运行中立刻生效（下一轮解码就用新表）。返回生效条数。"""
        cleaned: list[str] = []
        seen: set[str] = set()
        for term in terms or ():
            text = str(term).strip()
            if not text:
                continue
            key = text.casefold()
            if key in seen:
                continue
            seen.add(key)
            cleaned.append(text)
        if not self.supports_vocabulary:
            cleaned = []
        with self._vocab_lock:
            self._vocabulary = tuple(cleaned)
        return len(self._vocabulary)

    @property
    def hotwords(self) -> tuple[str, ...]:
        with self._vocab_lock:
            return self._vocabulary

    def _decode(self, pcm: np.ndarray):
        """一次解码：有词表就带上，没词表就走裸调用（省 prefill）。"""
        vocab = self.hotwords
        if vocab:
            return self._session.run(pcm, vocabulary=list(vocab))
        return self._session.run(pcm)

    def warmup(self, seconds: float = 1.0) -> float:
        """预热：第一次推理包含图调度与（Vulkan 下）着色器编译开销。"""
        if self._warmed_up:
            return 0.0
        # 用轻微噪声而不是全零：静音可能走模型的短路径，预热不到真正的推理图
        rng = np.random.default_rng(0)
        pcm = (rng.standard_normal(int(seconds * SAMPLE_RATE)) * 0.01).astype(np.float32)
        t0 = time.time()
        try:
            with self._lock:
                self._decode(pcm)
        except Exception:  # noqa: BLE001
            pass
        dt = time.time() - t0
        self._warmed_up = True
        return dt

    def transcribe(self, pcm: np.ndarray) -> AsrResult:
        pcm = np.ascontiguousarray(pcm, dtype=np.float32)
        if pcm.ndim != 1:
            raise ValueError("pcm 必须是一维 16 kHz 单声道 float32")
        t0 = time.time()
        with self._lock:
            result = self._decode(pcm)
        dt = time.time() - t0
        return AsrResult(
            text=(result.text or "").strip(),
            language=getattr(result, "language", None),
            audio_seconds=len(pcm) / SAMPLE_RATE,
            infer_seconds=dt,
        )

    def try_transcribe(self, pcm: np.ndarray) -> AsrResult | None:
        """不排队版本：拿不到锁就返回 None（实时字幕用，别拖住正式识别）。"""
        if not self._lock.acquire(blocking=False):
            return None
        try:
            result = self._decode(
                np.ascontiguousarray(pcm, dtype=np.float32).reshape(-1))
            return AsrResult(
                text=(result.text or "").strip(),
                language=getattr(result, "language", None),
                audio_seconds=len(pcm) / SAMPLE_RATE,
                infer_seconds=0.0,
            )
        finally:
            self._lock.release()

    def close(self) -> None:
        for closer in (getattr(self, "_session", None), getattr(self, "_model", None)):
            try:
                if closer is not None:
                    closer.close()
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self) -> "Qwen3ASR":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def build_asr(gguf_path: str | None = None, backend: str = "cpu",
             hotwords: list[str] | None = None) -> Qwen3ASR:
    """构建识别会话；gguf_path 为空时按 models 目录/旧位置自动找。"""
    if not gguf_path:
        from .models import qwen3_path

        found = qwen3_path()
        if found is None:
            raise FileNotFoundError(
                "找不到 Qwen3-ASR 模型。请运行 `lcsay --fetch-model` 下载，"
                "或在设置页点『下载模型』。"
            )
        gguf_path = str(found)
    return Qwen3ASR(str(gguf_path), backend=backend, hotwords=hotwords)
