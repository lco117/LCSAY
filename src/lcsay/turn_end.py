"""判断「这句话说完了没有」：Smart Turn v3.2（BSD-2-Clause，约 8.3 MB）的定位、下载与推理。

静音时长分不清「说完了」和「停下来想词」；这个模型听最近 8 秒的语气给一个
「说完了」的概率。麦克风和扬声器两个通道都用它。输入是 Whisper 那套 80 维对数梅尔谱，
这里用 numpy 直接算，不为它多带一个库。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np

from .downloader import download_file
from .paths import model_home, models_dir, require_model_home
from .vad import SAMPLE_RATE

FILE = "smart-turn-v3.2-cpu.onnx"
SIZE = 8_679_182
SHA256 = "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f"
_PATH = f"pipecat-ai/smart-turn-v3/resolve/f766f81d3cfdf7737ac64aad813d91bbfd56bf93/{FILE}"
URLS = ("https://modelscope.cn/api/v1/models/pipecat-ai/smart-turn-v3/repo"
        f"?Revision=master&FilePath={FILE}",
        f"https://huggingface.co/{_PATH}", f"https://hf-mirror.com/{_PATH}")

WINDOW_S = 8
WINDOW_SAMPLES = WINDOW_S * SAMPLE_RATE
N_FFT, HOP, N_MELS = 400, 160, 80
N_FRAMES = WINDOW_SAMPLES // HOP


def turn_dir() -> Path:
    return model_home("turn", Path(models_dir()) / "turn")


def model_path() -> Path:
    return turn_dir() / FILE


def installed() -> bool:
    path = model_path()
    return path.is_file() and path.stat().st_size == SIZE


def download(progress: Callable[[int, int], None] | None = None,
             cancel: threading.Event | None = None) -> None:
    """中断抛 `DownloadCanceled`，半截 `.part` 留着续传。"""
    require_model_home("turn")
    if not installed():
        download_file(URLS, model_path(), size=SIZE, sha256=SHA256,
                      progress=progress, cancel=cancel)


def _mel_filters() -> np.ndarray:
    """(80, 201) 的三角滤波器组：Slaney 刻度、按带宽归一，0~8 kHz。"""
    log_step = np.log(6.4) / 27.0

    def to_hz(mel: np.ndarray) -> np.ndarray:
        return np.where(mel < 15.0, mel * 200.0 / 3.0,
                        1000.0 * np.exp(log_step * (mel - 15.0)))

    top = 15.0 + np.log(SAMPLE_RATE / 2 / 1000.0) / log_step
    edges = to_hz(np.linspace(0.0, top, N_MELS + 2))
    freqs = np.linspace(0.0, SAMPLE_RATE / 2, N_FFT // 2 + 1)
    left, mid, right = edges[:-2, None], edges[1:-1, None], edges[2:, None]
    rise = (freqs - left) / (mid - left)
    fall = (right - freqs) / (right - mid)
    return (np.maximum(0.0, np.minimum(rise, fall)) * 2.0 / (right - left)).astype(np.float32)


_FILTERS = _mel_filters()
_HANN = np.hanning(N_FFT + 1)[:-1].astype(np.float32)


def features(pcm: np.ndarray) -> np.ndarray:
    """最近 8 秒 → (80, 800) 对数梅尔谱；不足 8 秒在**前面**补零（句尾永远贴着右边）。"""
    audio = np.asarray(pcm, dtype=np.float32).reshape(-1)[-WINDOW_SAMPLES:]
    if audio.size < WINDOW_SAMPLES:
        audio = np.concatenate([np.zeros(WINDOW_SAMPLES - audio.size, np.float32), audio])
    audio = (audio - audio.mean()) / np.sqrt(audio.var() + 1e-7)
    padded = np.pad(audio, N_FFT // 2, mode="reflect")
    frames = np.lib.stride_tricks.sliding_window_view(padded, N_FFT)[::HOP][:N_FRAMES]
    power = np.abs(np.fft.rfft(frames * _HANN, axis=1)) ** 2
    mel = np.log10(np.maximum(_FILTERS @ power.T.astype(np.float32), 1e-10))
    return ((np.maximum(mel, mel.max() - 8.0) + 4.0) / 4.0).astype(np.float32)


class TurnEndModel:
    def __init__(self, path: str | Path) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        options.enable_cpu_mem_arena = False    # 用完就还：少占 30 MB，每次慢约 10 毫秒
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self._session = ort.InferenceSession(str(path), options,
                                             providers=["CPUExecutionProvider"])

    def probability(self, pcm: np.ndarray) -> float:
        """这段 16 kHz 音频的末尾「说完了」的概率，0~1。"""
        out = self._session.run(None, {"input_features": features(pcm)[None]})
        return float(np.asarray(out[0]).reshape(-1)[0])
