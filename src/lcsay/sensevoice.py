"""SenseVoice Small 推理封装：只用 CPU，不碰显卡。

模型来自魔搭官方仓 `iic/SenseVoiceSmall-onnx`（Apache-2.0）：
  model_quant.onnx（int8，约 230 MiB）+ am.mvn（特征归一化）+ tokens.json（词表）

为什么要有它（实测，RTX 3060 Laptop / i7，WenetSpeech test_meeting 300 句人工标注）：
  Qwen3-ASR 0.6B（vulkan）字错率 6.5%，SenseVoice（cpu 2 线程）7.5%；
  SenseVoice 一句 7 秒的话约 0.4 秒，常驻占 2 个核，**不占显卡**。
  游戏把显卡吃满的机器上，它是「实时字幕照开、帧数不掉」的那个选项。

它不是逐字生成的结构（非自回归，CTC），所以：
  * 不支持热词：没有把词表塞给模型的入口。`supports_vocabulary = False`，
    界面据此把热词开关置灰，不假装生效。
  * 只认 中 / 英 / 日 / 韩 / 粤 五种语言（见 `LANGUAGES`）。

不依赖 sherpa-onnx / funasr：sherpa-onnx 自带一份 onnxruntime，和本项目的那份
同进程加载在 Windows 上容易打架；这里只用项目已有的 onnxruntime + numpy，
前端（Kaldi 风格 fbank → LFR 拼帧 → CMVN）照 FunASR 的 WavFrontend 写。
实现与 sherpa-onnx 的结果核对过（同一批 300 句，字错率一致，见提交说明）。

对外接口和 `asr.Qwen3ASR` 一样：transcribe / try_transcribe / set_hotwords /
hotwords / warmup / close / load_seconds / backend。
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

import numpy as np

from .asr import AsrResult, spoken

SAMPLE_RATE = 16000
THREADS = 2                      # 实测 2 线程最划算：4 线程不更快，只多占核

# 前端参数（config.yaml 的 frontend_conf）
FRAME_LEN = 400                  # 25 ms
FRAME_SHIFT = 160                # 10 ms
N_FFT = 512
N_MELS = 80
PREEMPH = 0.97
LFR_M = 7
LFR_N = 6

#: 模型的语言提示 id（FunASR 的 lid_dict）。不在表里的一律 auto。
LANGUAGES = {"auto": 0, "zh": 3, "en": 4, "yue": 7, "ja": 11, "ko": 12}
WITH_ITN = 14                    # 带标点、数字写成阿拉伯数字（翻译切句要标点）
BLANK_ID = 0

_TAG = re.compile(r"<\|[^|]*\|>")


def supported_language(code: str) -> bool:
    """源语言能不能交给 SenseVoice：auto 和五种语言之一（zh-CN 这类按前缀算）。"""
    base = (code or "auto").lower().split("-")[0].split("_")[0]
    if base in ("zh", "cmn", "wuu"):
        base = "zh"
    return base in LANGUAGES


def _mel_banks() -> np.ndarray:
    """Kaldi 的三角梅尔滤波器组：(N_MELS, N_FFT // 2)，低频 20 Hz，高频到奈奎斯特。"""
    def mel(f):
        return 1127.0 * np.log(1.0 + np.asarray(f, dtype=np.float64) / 700.0)

    n_bins = N_FFT // 2
    fft_freqs = np.arange(n_bins) * SAMPLE_RATE / N_FFT
    lo, hi = mel(20.0), mel(SAMPLE_RATE / 2)
    delta = (hi - lo) / (N_MELS + 1)
    centers = lo + delta * np.arange(N_MELS + 2)
    m = mel(fft_freqs)
    banks = np.zeros((N_MELS, n_bins), dtype=np.float64)
    for i in range(N_MELS):
        left, center, right = centers[i], centers[i + 1], centers[i + 2]
        up = (m - left) / (center - left)
        down = (right - m) / (right - center)
        banks[i] = np.maximum(0.0, np.minimum(up, down))
    return banks.astype(np.float32)


_BANKS = _mel_banks()
_WINDOW = (0.54 - 0.46 * np.cos(2 * np.pi * np.arange(FRAME_LEN) / (FRAME_LEN - 1))
           ).astype(np.float32)


def fbank(pcm: np.ndarray) -> np.ndarray:
    """16 kHz float32 [-1, 1] → (帧数, 80) 的对数梅尔能量。和 kaldi-native-fbank 同参数：
    snip_edges、去直流、预加重 0.97、汉明窗、功率谱、dither=0；样本先放大到 int16 量级。"""
    x = np.asarray(pcm, dtype=np.float32) * 32768.0
    if len(x) < FRAME_LEN:
        return np.zeros((0, N_MELS), dtype=np.float32)
    n = 1 + (len(x) - FRAME_LEN) // FRAME_SHIFT
    idx = np.arange(FRAME_LEN)[None, :] + FRAME_SHIFT * np.arange(n)[:, None]
    frames = x[idx]
    frames = frames - frames.mean(axis=1, keepdims=True)
    frames = np.concatenate(
        [frames[:, :1] * (1.0 - PREEMPH), frames[:, 1:] - PREEMPH * frames[:, :-1]], axis=1)
    frames *= _WINDOW
    spec = np.fft.rfft(frames, n=N_FFT, axis=1)[:, : N_FFT // 2]
    power = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)
    energy = power @ _BANKS.T
    return np.log(np.maximum(energy, np.finfo(np.float32).eps)).astype(np.float32)


def lfr(feats: np.ndarray) -> np.ndarray:
    """低帧率拼帧：每 6 帧取一次、一次拼 7 帧（左边先补 3 个首帧，右边不够就重复末帧）。"""
    t = feats.shape[0]
    if t == 0:
        return np.zeros((0, N_MELS * LFR_M), dtype=np.float32)
    pad = (LFR_M - 1) // 2
    feats = np.concatenate([np.repeat(feats[:1], pad, axis=0), feats], axis=0)
    t_lfr = int(np.ceil(t / LFR_N))
    need = (t_lfr - 1) * LFR_N + LFR_M
    if feats.shape[0] < need:
        feats = np.concatenate([feats, np.repeat(feats[-1:], need - feats.shape[0], axis=0)])
    idx = np.arange(LFR_M)[None, :] + LFR_N * np.arange(t_lfr)[:, None]
    return feats[idx].reshape(t_lfr, N_MELS * LFR_M)


def load_cmvn(path: str | Path) -> tuple[np.ndarray, np.ndarray]:
    """读 Kaldi nnet 文本格式的 am.mvn：<AddShift> 一行是 -均值，<Rescale> 一行是 1/标准差。"""
    text = Path(path).read_text(encoding="utf-8")
    vectors = re.findall(r"<LearnRateCoef>\s+\S+\s+\[([^\]]*)\]", text)
    if len(vectors) < 2:
        raise ValueError(f"am.mvn 格式不对：{path}")
    shift = np.array(vectors[0].split(), dtype=np.float32)
    scale = np.array(vectors[1].split(), dtype=np.float32)
    if shift.shape != (N_MELS * LFR_M,) or scale.shape != shift.shape:
        raise ValueError(f"am.mvn 维度不对：{shift.shape} / {scale.shape}")
    return shift, scale


def decode_tokens(ids, vocab: list[str]) -> str:
    """CTC 贪心：合并相邻重复、去空白，再按 SentencePiece 规则拼字、去掉 <|zh|> 这类标签。"""
    out: list[str] = []
    prev = -1
    for i in ids:
        i = int(i)
        if i != prev and i != BLANK_ID and 0 <= i < len(vocab):
            out.append(vocab[i])
        prev = i
    text = _TAG.sub("", "".join(out)).replace("▁", " ")
    return spoken(re.sub(r"\s+", " ", text))


class SenseVoiceASR:
    """常驻进程内的 SenseVoice 会话（CPU）。和 `Qwen3ASR` 同一套接口。"""

    backend = "sensevoice"
    supports_vocabulary = False

    def __init__(self, model_dir: str | Path, threads: int = THREADS,
                 language: str = "auto", hotwords=None) -> None:
        import onnxruntime as ort

        del hotwords                                  # 不支持，接口上收下就算
        d = Path(model_dir)
        t0 = time.time()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, int(threads))
        opts.inter_op_num_threads = 1
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self._session = ort.InferenceSession(
            str(d / "model_quant.onnx"), sess_options=opts, providers=["CPUExecutionProvider"])
        self._shift, self._scale = load_cmvn(d / "am.mvn")
        self._vocab: list[str] = json.loads((d / "tokens.json").read_text(encoding="utf-8"))
        self.gguf_path = str(d)                       # 引擎日志按这个字段打模型位置
        self.language = language
        self.load_seconds = time.time() - t0
        self._lock = threading.Lock()

    # ---- 热词：不支持，保留同名接口 ----
    def set_hotwords(self, terms) -> int:
        return 0

    @property
    def hotwords(self) -> tuple[str, ...]:
        return ()

    def set_language(self, code: str) -> None:
        self.language = code or "auto"

    def _lang_id(self) -> int:
        base = (self.language or "auto").lower().split("-")[0].split("_")[0]
        return LANGUAGES.get("zh" if base in ("cmn", "wuu") else base, 0)

    def _decode(self, pcm: np.ndarray) -> str:
        feats = lfr(fbank(pcm))
        if feats.shape[0] == 0:
            return ""
        feats = (feats + self._shift) * self._scale
        logits, lens = self._session.run(None, {
            "speech": feats[None, :, :].astype(np.float32),
            "speech_lengths": np.array([feats.shape[0]], dtype=np.int32),
            "language": np.array([self._lang_id()], dtype=np.int32),
            "textnorm": np.array([WITH_ITN], dtype=np.int32),
        })
        n = int(lens[0])
        return decode_tokens(logits[0, :n].argmax(axis=-1), self._vocab)

    def warmup(self, seconds: float = 1.0) -> float:
        t0 = time.time()
        self.transcribe(np.zeros(int(SAMPLE_RATE * seconds), dtype=np.float32))
        return time.time() - t0

    def transcribe(self, pcm: np.ndarray) -> AsrResult:
        pcm = np.ascontiguousarray(pcm, dtype=np.float32)
        if pcm.ndim != 1:
            raise ValueError("pcm 必须是一维 16 kHz 单声道 float32")
        t0 = time.time()
        with self._lock:
            text = self._decode(pcm)
        return AsrResult(text=text, language=None, audio_seconds=len(pcm) / SAMPLE_RATE,
                         infer_seconds=time.time() - t0)

    def try_transcribe(self, pcm: np.ndarray) -> AsrResult | None:
        """不排队版本：拿不到锁就返回 None（实时字幕用，别拖住正式识别）。"""
        if not self._lock.acquire(blocking=False):
            return None
        try:
            text = self._decode(np.ascontiguousarray(pcm, dtype=np.float32).reshape(-1))
            return AsrResult(text=text, language=None, audio_seconds=len(pcm) / SAMPLE_RATE,
                             infer_seconds=0.0)
        finally:
            self._lock.release()

    def close(self) -> None:
        self._session = None

    def __enter__(self) -> SenseVoiceASR:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
