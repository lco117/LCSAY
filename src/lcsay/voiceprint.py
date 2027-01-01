"""一段音频 → 能不能认人、声纹是什么、里面有哪些单人段。只用 numpy + onnxruntime。

- 人声：内置的 Silero VAD。
- 多人：pyannote segmentation-3.0（powerset：0 静音，1~3 本窗里的某一个人，4~6 两人重叠），
  再加一道「句内相隔窗口的声纹差太多」。
- 声纹：CAM++，输入 80 维 kaldi 风格 fbank，输出归一化后的 192 维向量。

门限是在实录上逐条听辨定下来的：宁可什么都不标，也不标错。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .vad import BLOCK_SAMPLES, SileroVadModel, Vad, default_model_path

RATE = 16000

MIN_LINE_S = 2.0         # 整句人声短于此不匹配
MIN_PIECE_S = 1.5        # 多人句里切出的单人段，人声短于此不匹配、也不能入声纹
MIN_LOOSE_S = 0.6        # 开了「短句也标」：人声到这么长就试着对已编号的人
OVERLAP_MAX = 0.10       # 重叠帧占人声帧超过此视为多人
OTHER_MAX = 0.20         # 非主要说话人帧占比超过此视为多人
WINDOW_MIN = 0.30        # 句内相隔窗口相似度低于此视为多人

SEG_WINDOW = 10 * RATE
SEG_SHORTEST = 2 * RATE                  # 更短的补到这么长；再长就不补，耗时和长度成正比
SEG_STEP, SEG_OFFSET = 270, 495          # 分割模型第 i 帧的中心 = i * 270 + 495
MIN_RUN_S, MIN_OVERLAP_S, JOIN_GAP_S = 0.6, 0.3, 0.5
RUN_PAD = 800

#: 能自动收成声纹样本的句子要更干净：人声至少这么久，叠着的、别人说的最多占这么多
CLEAN_S, CLEAN_OVERLAP, CLEAN_OTHER = 2.5, 0.02, 0.05

STATUS_SHORT, STATUS_MULTI = "short", "multi"

#: 别人说话时在旁边应一两声（「哦哦」「啊啊」、笑一下）：一共不到这么久，说话的人至少是他的几倍
ASIDE_MAX_S, ASIDE_TIMES = 1.2, 2.5


def is_aside(main: float, other: float) -> bool:
    """一个人说了 `main` 秒，另一个人 `other` 秒：后面这个只是应了一两声。"""
    return main > 0 and other <= ASIDE_MAX_S and main >= ASIDE_TIMES * other


def _mel_bank(n_mels: int = 80, n_fft: int = 512, low: float = 20.0,
              high: float = 8000.0) -> np.ndarray:
    def mel(f):
        return 1127.0 * np.log1p(f / 700.0)

    edges = np.linspace(mel(low), mel(high), n_mels + 2)
    bins = mel(np.arange(n_fft // 2 + 1) * RATE / n_fft)
    left, mid, right = edges[:-2, None], edges[1:-1, None], edges[2:, None]
    up = (bins - left) / (mid - left)
    down = (right - bins) / (right - mid)
    return np.maximum(0.0, np.minimum(up, down)).astype(np.float32)


_BANK = _mel_bank()
_WINDOW = (np.hanning(400) ** 0.85).astype(np.float32)       # kaldi 的 povey 窗


def fbank(x: np.ndarray) -> np.ndarray:
    """25 ms / 10 ms，逐帧去直流、预加重，取对数后减整段均值。至少要 400 个采样点。"""
    frames = np.lib.stride_tricks.sliding_window_view(x, 400)[::160].astype(np.float32)
    frames = frames - frames.mean(axis=1, keepdims=True)
    frames[:, 1:] -= 0.97 * frames[:, :-1].copy()
    frames[:, 0] *= 1 - 0.97
    power = np.abs(np.fft.rfft(frames * _WINDOW, 512)) ** 2
    feat = np.log(np.maximum(power @ _BANK.T, 1.19e-7)).astype(np.float32)
    return feat - feat.mean(axis=0)


@dataclass
class Analysis:
    seconds: float                    # 人声时长
    status: str                       # "" 可以认人 | short | multi
    vec: np.ndarray | None = None
    #: 旁边有人应了一两声：声纹取自说话那个人单独说的部分，只用来匹配
    aside: bool = False
    #: 够长、从头到尾几乎只有他一个人的声音：可以自动收成声纹样本
    clean: bool = True

    def __post_init__(self) -> None:
        if self.status or self.aside:           # 太短的、有人插话的从不当样本
            self.clean = False


@dataclass
class Span:
    """一段里的一块：`voice` 单人、`overlap` 两人叠着。"""

    start: int
    stop: int
    kind: str
    seconds: float = 0.0              # 人声时长
    vec: np.ndarray | None = None     # 够长且声音一致的单人段才有


def runs(classes: np.ndarray, at: np.ndarray, length: int) -> list[tuple[int, int, str]]:
    """逐帧类别 → [(起, 止, voice|overlap)]。换人与重叠处断开，短静音并进同一段。"""
    out: list[tuple[int, int, str]] = []
    current: list | None = None                       # [类别, 起, 止]

    def close() -> None:
        nonlocal current
        if current is not None:
            who, start, stop = current
            kind = "overlap" if who >= 4 else "voice"
            floor = MIN_OVERLAP_S if kind == "overlap" else MIN_RUN_S
            if stop - start >= floor * RATE:
                pad = 0 if kind == "overlap" else RUN_PAD
                out.append((max(0, int(start) - pad), min(length, int(stop) + pad), kind))
        current = None

    for cls, pos in zip(classes, at, strict=True):
        if cls == 0:
            if current is not None and pos - current[2] > JOIN_GAP_S * RATE:
                close()
            continue
        who = 4 if cls >= 4 else int(cls)             # 哪两个人重叠不重要，都算重叠
        if current is None or current[0] != who:
            close()
            current = [who, pos, pos]
        else:
            current[2] = pos
    close()
    return out


def segmentation_session(path: str | Path, threads: int = 1):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = max(1, int(threads))
    options.enable_cpu_mem_arena = False
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def segment_classes(session, part: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """不超过 10 秒的一块 → (逐帧类别, 帧中心采样点)。类别：0 静音，1～3 单人，4～6 重叠。"""
    buf = np.zeros(max(SEG_SHORTEST, len(part)), np.float32)
    buf[:len(part)] = part
    cls = session.run(None, {"x": buf[None, None]})[0][0].argmax(-1)
    at = np.arange(len(cls)) * SEG_STEP + SEG_OFFSET
    inside = at < len(part)
    return cls[inside], at[inside]


class VoiceModels:
    """三个 ONNX 会话。不是线程安全的：只在认人的工作线程里用。"""

    def __init__(self, embed_model: str | Path, segmentation_model: str | Path,
                 threads: int = 1, window_min: float = WINDOW_MIN,
                 vad: Vad | None = None) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, int(threads))    # 机器还要跑游戏
        options.enable_cpu_mem_arena = False    # 否则按最长那句攒着不还（多占约 130 MB）
        providers = ["CPUExecutionProvider"]
        self._embed = ort.InferenceSession(str(embed_model), options, providers=providers)
        self._seg = ort.InferenceSession(str(segmentation_model), options, providers=providers)
        self._vad: Vad = vad or SileroVadModel(default_model_path())
        self.window_min = window_min      # 句内窗口相似度的下限，随声纹模型的得分尺度变
        #: 最近一句的分段结果：先看是不是多人、是再切开，两步用的是同一份，不算两遍
        self._last: tuple[np.ndarray, list[tuple[np.ndarray, np.ndarray]]] | None = None

    def voiced(self, x: np.ndarray) -> np.ndarray:
        """只留有人声的部分。"""
        self._vad.reset()
        n = len(x) // BLOCK_SAMPLES
        if not n:
            return x[:0]
        probs = np.array([self._vad.probability(x[i * BLOCK_SAMPLES:(i + 1) * BLOCK_SAMPLES])
                          for i in range(n)])
        keep = np.convolve((probs >= 0.5).astype(float), np.ones(3), "same") > 0
        return x[:n * BLOCK_SAMPLES][np.repeat(keep[:n], BLOCK_SAMPLES)]

    def embed(self, x: np.ndarray) -> np.ndarray:
        out = self._embed.run(None, {"x": fbank(x)[None]})[0][0]
        return (out / (np.linalg.norm(out) or 1.0)).astype(np.float32)

    def _classes(self, part: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """不超过 10 秒的一块 → (逐帧类别, 帧中心采样点)。"""
        return segment_classes(self._seg, part)

    def _parts(self, x: np.ndarray) -> list[tuple[np.ndarray, np.ndarray]]:
        """整句按 10 秒一块的分段结果。"""
        if self._last is None or self._last[0] is not x:
            self._last = (x, [self._classes(x[a:a + SEG_WINDOW])
                              for a in range(0, len(x), SEG_WINDOW)])
        return self._last[1]

    def frames(self, part: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """不超过 10 秒的一块 → (逐帧类别, 帧中心采样点)。类别：0 静音，1～3 单人，4～6 重叠。"""
        return self._classes(part)

    def crowding(self, x: np.ndarray) -> tuple[float, float]:
        """(重叠帧占比, 非主要说话人帧占比)。"""
        total = over = other = 0
        for cls, _at in self._parts(x):
            cls = cls[cls > 0]
            if not len(cls):
                continue
            member = np.stack([np.isin(cls, s) for s in ((1, 4, 5), (2, 4, 6), (3, 5, 6))])
            main = int(np.argmax(member.sum(1)))
            total += len(cls)
            over += int((cls >= 4).sum())
            other += int((cls != main + 1).sum())
        return (over / total, other / total) if total else (0.0, 0.0)

    def main_only(self, x: np.ndarray) -> np.ndarray | None:
        """一个人在说、别人只应了一两声：留下说话那个人单独说的部分。不是这样返回 None。"""
        mask, main_s, other_s = np.zeros(len(x), dtype=bool), 0.0, 0.0
        for index, (cls, at) in enumerate(self._parts(x)):
            active = [np.isin(cls, s) for s in ((1, 4, 5), (2, 4, 6), (3, 5, 6))]
            main = int(np.argmax([frames.sum() for frames in active]))
            main_s += float(active[main].sum()) * SEG_STEP / RATE
            other_s += float(((cls > 0) & (cls != main + 1)).sum()) * SEG_STEP / RATE
            for pos in at[cls == main + 1] + index * SEG_WINDOW:
                mask[max(0, pos - SEG_STEP // 2):pos + SEG_STEP // 2 + 1] = True
        return x[mask] if mask.any() and is_aside(main_s, other_s) else None

    def consistent(self, voice: np.ndarray) -> bool:
        """3 秒以上的人声：相隔 1.5 秒的两个窗口声纹差太多，说明中途换了人。"""
        window, hop = int(1.5 * RATE), int(0.75 * RATE)
        if len(voice) < 3 * RATE:
            return True
        vecs = [self.embed(voice[a:a + window])
                for a in range(0, len(voice) - window + 1, hop)]
        return all(float(vecs[i] @ vecs[i + 2]) >= self.window_min for i in range(len(vecs) - 2))

    def analyse(self, x: np.ndarray, loose: bool = False) -> Analysis:
        """整句：能认就给声纹，认不了说明原因。`loose`：短句也给声纹（只用来匹配）。"""
        voice = self.voiced(x)
        seconds = len(voice) / RATE
        if seconds < MIN_LINE_S:
            vec = self.embed(voice) if loose and seconds >= MIN_LOOSE_S else None
            return Analysis(seconds, STATUS_SHORT, vec)
        overlap, other = self.crowding(x)
        crowded = overlap > OVERLAP_MAX or other > OTHER_MAX
        if not crowded and self.consistent(voice):
            clean = (seconds >= CLEAN_S and overlap <= CLEAN_OVERLAP and other <= CLEAN_OTHER)
            return Analysis(seconds, "", self.embed(voice), clean=clean)
        alone = self.main_only(x) if crowded else None
        voice = self.voiced(alone) if alone is not None else voice[:0]
        seconds_alone = len(voice) / RATE
        if seconds_alone < MIN_LOOSE_S or not self.consistent(voice):
            return Analysis(seconds, STATUS_MULTI)
        if seconds_alone < MIN_LINE_S:
            return Analysis(seconds, STATUS_SHORT, self.embed(voice) if loose else None, aside=True)
        return Analysis(seconds, "", self.embed(voice), aside=True)

    def piece(self, x: np.ndarray, loose: bool = False) -> tuple[float, np.ndarray | None]:
        """一个单人段：(人声时长, 声纹或 None)。"""
        voice = self.voiced(x)
        seconds = len(voice) / RATE
        shortest = MIN_LOOSE_S if loose else MIN_PIECE_S
        if seconds < shortest or not self.consistent(voice):
            return seconds, None
        return seconds, self.embed(voice)

    def split(self, x: np.ndarray, should_stop: Callable[[], bool] | None = None,
              loose: bool = False) -> list[Span]:
        """把多人的一句切成单人段与重叠段。"""
        found: list[tuple[int, int, str]] = []
        for index, (cls, at) in enumerate(self._parts(x)):
            a = index * SEG_WINDOW
            found += [(a + s, a + e, kind)
                      for s, e, kind in runs(cls, at, min(SEG_WINDOW, len(x) - a))]
        self._last = None
        spans = []
        for start, stop, kind in found:
            if should_stop is not None and should_stop():
                break
            span = Span(start, stop, kind)
            if kind == "voice":
                whole = start - start % BLOCK_SAMPLES       # 从整块处切起，人声判断不用重算
                span.seconds, span.vec = self.piece(x[whole:stop], loose)
            spans.append(span)
        return spans
