"""显卡和 CPU 哪个识别得快：用同一段内置语音各跑一遍。

有些机器 CPU 比显卡快（老显卡、核显），一刀切默认显卡并不对。
"""

from __future__ import annotations

import logging
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .asr import build_asr

log = logging.getLogger("asr_bench")

CLIP = Path(__file__).with_name("assets") / "bench_zh.wav"      # 16 kHz 单声道，系统语音合成
BACKENDS = ("vulkan", "cpu")
ROUNDS = 2                      # 取快的那次，偶发卡顿不算数
#: 跑到一半进程没了（显卡驱动崩在原生层）时设置里会停在这个值，下次启动不再自动跑
PENDING = "pending"


@dataclass
class BenchResult:
    seconds: dict[str, float | None] = field(default_factory=dict)      # None = 这个后端跑不起来

    @property
    def recommended(self) -> str:
        """快的那个；一个都跑不起来返回空串。"""
        usable = {name: took for name, took in self.seconds.items() if took is not None}
        return min(usable, key=lambda name: usable[name]) if usable else ""


def load_clip(path: Path = CLIP) -> np.ndarray:
    with wave.open(str(path), "rb") as fh:
        frames = fh.readframes(fh.getnframes())
    return np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0


def run(model_path: str, backends=BACKENDS, build: Callable = build_asr,
        progress: Callable[[str, dict[str, float | None]], None] | None = None) -> BenchResult:
    """逐个后端加载、预热、识别，用完就释放。耗时几秒到十几秒。

    `progress(后端, 已经测完的耗时)`：开始测下一个之前调一次。
    """
    pcm = load_clip()
    result = BenchResult()
    for backend in backends:
        asr = None
        if progress is not None:
            progress(backend, dict(result.seconds))
        try:
            asr = build(model_path, backend=backend)
            asr.warmup()
            result.seconds[backend] = min(
                asr.transcribe(pcm).infer_seconds for _ in range(ROUNDS))
        except Exception as exc:  # noqa: BLE001
            log.warning("%s 测速失败：%s", backend, exc)
            result.seconds[backend] = None
        finally:
            if asr is not None:
                asr.close()
    log.info("识别后端测速：%s → 推荐 %s", result.seconds, result.recommended or "—")
    return result
