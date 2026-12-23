"""几个人同时说话时，按声音的方向把他们分开，各自单独识别。

VRChat 给每个人的声音做了 3D 定位，同一个人的声音在左右两路里的大小和先后都有固定差别。
两个人站在不同方向时，每个频率上都能解出一个 2×2 的矩阵把两路声音拆成两个人（定音盲分离，
AuxIVA）：先按左右音量的比粗估两个方向当起点，再靠「同一个人的各个频率一起响、一起停」收准。
不给起点的话，几轮下来还没收敛，有时拆完比不拆还糟。

- 只在一句定稿时做：4 秒音频约 20 毫秒。
- 两路声音最多拆成两个人；第三个人会混进其中一路。
- 两人几乎在同一方向时帮助不大，方向差得越开越准。

采集线程只多存一份「右减左」的差（`StereoTap`），主流程照旧用单声道，两边互不影响。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np

from .audio import StreamResampler
from .vad import SAMPLE_RATE

#: 留最近这么多秒的左右差：比一句话的上限长
KEEP_S = 40.0
#: 一次对齐这么多采样点
BLOCK = 1024
#: 一句里至少这么大比例能找到左右两路，才拆
MIN_FOUND = 0.8
FFT, HOP = 768, 384
ROUNDS = 8
#: 只在这个频段里拆（Hz）；再往上对听清字没有帮助
LOW_HZ, HIGH_HZ = 100.0, 7000.0
#: 估出来的两个方向至少隔这么开，不然倒不出起点
MIN_APART = 0.04
#: 拆完以后，每个时刻每个频率里不属于这个人的部分最多压到这么小
FLOOR = 0.1
#: 两路里弱的那路比强的低这么多，就当没有第二个人
MIN_RATIO = 0.06
#: 两半的音量起伏这么像、或者方向差这么小，就是一个人被劈成了两半。实录里叠着说的两个人，
#: 起伏的相关系数 95% 在 0.25 以下；一个人劈开的多在 0.3～0.7
SAME_RHYTHM, SAME_PLACE = 0.35, 0.08
#: 小模型没看出有几个人时，两边要够响、离得够开才信：弱的至少有强的这么多，方向差至少这么大
CLEAR_RATIO, CLEAR_APART = 0.2, 0.15
#: 拆出来的两个人里，至少有一个离最响的方向不超过这么远
OFF_PLACE = 0.12
#: 左右两路去掉相同的部分后，剩下的能量不到这么多，就当是同一路声音
SAME_SOUND = 1e-6
#: 看音量起伏时一格多长（25 毫秒）
RHYTHM = SAMPLE_RATE // 40


class StereoTap:
    """存最近一段立体声，供定稿时按单声道那份找回对应的左右两路。

    单声道经过重采样、切块、补静音才到识别那边，时间轴对不上；所以这里用同样的办法
    也算一份单声道，按内容去找。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._size = int(KEEP_S * SAMPLE_RATE)
        self._rate = 0
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._mono: list[np.ndarray] = []
            self._side: list[np.ndarray] = []
            self._held = 0
            self._rate = 0

    def feed(self, raw: np.ndarray, channels: int, rate: int) -> None:
        """采集线程：一个回调的交错采样。只有一个声道时没有方向可分，不存。"""
        if channels < 2:
            return
        grid = np.asarray(raw, dtype=np.float32).reshape(-1, channels)
        with self._lock:
            if self._rate != rate:
                self._rate = rate
                self._to_mono = StreamResampler(rate, SAMPLE_RATE)
                self._to_side = StreamResampler(rate, SAMPLE_RATE)
            mono = self._to_mono.process(grid[:, :2].mean(axis=1))
            side = self._to_side.process((grid[:, 1] - grid[:, 0]) * 0.5)
            self._mono.append(np.array(mono))
            self._side.append(np.array(side))
            self._held += mono.size
            while self._mono and self._held - self._mono[0].size >= self._size:
                self._held -= self._mono.pop(0).size
                self._side.pop(0)

    def stereo_of(self, audio: np.ndarray) -> np.ndarray | None:
        """识别用的这段单声道对应的左右两路（采样, 2）；大半找不到时返回 None。"""
        with self._lock:
            if not self._mono:
                return None
            mono, side = np.concatenate(self._mono), np.concatenate(self._side)
        diff = np.zeros(audio.size, dtype=np.float32)
        after = -1                      # 上一块后面紧接着的位置：多半就是这一块
        found = loud = 0
        for start in range(0, audio.size, BLOCK):
            block = audio[start:start + BLOCK]
            key = int(np.argmax(np.abs(block)))
            if abs(float(block[key])) < 1e-5:
                continue                # 补进来的静音，没有左右之分
            loud += block.size
            at = after if self._fits(mono, block, after) else -1
            if at < 0:
                spots = np.flatnonzero(mono == block[key])[::-1] - key
                at = next((int(spot) for spot in spots if self._fits(mono, block, int(spot))), -1)
            if at < 0:
                after = -1
                continue
            diff[start:start + block.size] = side[at:at + block.size]
            found += block.size
            after = at + block.size
        if not loud or found < MIN_FOUND * loud:
            return None
        return np.stack([audio - diff, audio + diff], axis=1)

    @staticmethod
    def _fits(mono: np.ndarray, block: np.ndarray, at: int) -> bool:
        return 0 <= at <= mono.size - block.size and np.array_equal(
            mono[at:at + block.size], block)


@dataclass(frozen=True)
class Voice:
    """拆出来的一个人。`pan`：-1 最左，+1 最右。"""

    pan: float
    audio: np.ndarray


def _directions(x0: np.ndarray, x1: np.ndarray) -> tuple[float, float]:
    """左右两路的频谱 → 两个人大概在哪（声像）：最响的那个，和另一个。

    说话时每个时刻每个频率多半只有一个人在响，那一点的左右音量比就是他的方向。统计出来最高的
    那个峰是最响的人；离他远一点的声音，看左右哪边多，那边的平均位置是另一个人。
    """
    left, right = np.abs(x0), np.abs(x1)
    pan = (right - left) / (left + right + 1e-9)
    power = left ** 2 + right ** 2
    weight = np.sqrt(power / (power.sum(axis=1, keepdims=True) + 1e-9))     # 各频率一样重
    heard = np.abs(pan) < 0.95                  # 只有一边有声的是底噪
    count, edges = np.histogram(pan[heard], 80, (-1.0, 1.0), weights=weight[heard])
    count = np.convolve(count, (0.25, 0.5, 0.25), "same")
    at = (edges[1:] + edges[:-1]) / 2

    def middle(part) -> float | None:
        total = float(count[part].sum())
        return float((at * count)[part].sum()) / total if total > 0 else None

    top = int(np.argmax(count))
    first = middle(slice(max(0, top - 1), top + 2)) or 0.0
    sides = (at < first - SAME_PLACE, at > first + SAME_PLACE)
    second = middle(max(sides, key=lambda side: float(count[side].sum())))
    if second is None or abs(second - first) < MIN_APART:
        second = first + (MIN_APART if first <= 0 else -MIN_APART)
    return first, second


def _unmix(x0: np.ndarray, x1: np.ndarray, low: float, high: float) -> np.ndarray:
    """左右两路的频谱（频率, 帧）→ 每个频率的 2×2 拆分矩阵（人, 耳, 频率），已取共轭。
    `low`、`high`：两个人大概的方向，左边的在前。"""
    bins, frames = x0.shape
    p00, p11, p01 = np.abs(x0) ** 2, np.abs(x1) ** 2, x0 * x1.conj()
    tiny = 1e-9
    w = np.zeros((2, 2, bins), dtype=np.complex64)
    # 声像 p 的人在左右耳里各是 1-p、1+p：把这两个人的混合矩阵倒过来就是起点
    span = 2.0 * (high - low)
    w[0, 0], w[0, 1] = (1.0 + high) / span, -(1.0 - high) / span
    w[1, 0], w[1, 1] = -(1.0 + low) / span, (1.0 - low) / span
    for _ in range(ROUNDS):
        for one in (0, 1):
            y = w[one, 0].conj()[:, None] * x0 + w[one, 1].conj()[:, None] * x1
            weight = 1.0 / (np.sqrt((y.real ** 2 + y.imag ** 2).sum(axis=0)) + 1e-6)
            v00, v11 = p00 @ weight / frames + tiny, p11 @ weight / frames + tiny
            v01 = p01 @ weight / frames
            h = w.conj()
            (a, b), (c, d) = ((h[r, 0] * v00 + h[r, 1] * v01.conj(), h[r, 0] * v01 + h[r, 1] * v11)
                              for r in (0, 1))
            det = a * d - b * c + 1e-20
            u0, u1 = (d / det, -c / det) if one == 0 else (-b / det, a / det)
            power = (np.abs(u0) ** 2 * v00 + np.abs(u1) ** 2 * v11
                     + 2 * (u0.conj() * v01 * u1).real)
            norm = np.sqrt(np.maximum(power, 1e-20))
            w[one, 0], w[one, 1] = u0 / norm, u1 / norm
    return w.conj()


def _one_person(a: Voice, b: Voice) -> bool:
    """拆出来的两半其实是同一个人：几乎在一个方向，或者一起响一起停。"""
    if abs(a.pan - b.pan) < SAME_PLACE:
        return True
    size = len(a.audio) // RHYTHM * RHYTHM
    beat = [np.sqrt((voice.audio[:size].reshape(-1, RHYTHM) ** 2).mean(axis=1)) for voice in (a, b)]
    return float(np.corrcoef(*beat)[0, 1]) > SAME_RHYTHM


def clearly_two(voices: list[Voice]) -> bool:
    """光看拆出来的结果，就能断定是两个人。"""
    if len(voices) < 2:
        return False
    loud = [float(np.sqrt(np.mean(voice.audio ** 2))) for voice in voices]
    return (min(loud) >= CLEAR_RATIO * max(loud)
            and abs(voices[0].pan - voices[1].pan) >= CLEAR_APART)


def split_voices(stereo: np.ndarray) -> list[Voice]:
    """（采样, 2）→ 从左到右的两个人；其实只有一个人在响时返回空表。"""
    size = len(stereo)
    if size < SAMPLE_RATE or float(np.abs(stereo).max()) < 1e-4:
        return []
    left, right = (stereo[:, ear].astype(np.float64) for ear in (0, 1))
    both_loud = float(left @ left) * float(right @ right)
    if both_loud - float(left @ right) ** 2 <= SAME_SOUND * both_loud:
        return []                       # 左右只差一个音量（单声道的声音）：只有一个方向，没得分
    window = np.sqrt(np.hanning(FFT + 1)[:FFT]).astype(np.float32)
    padded = np.pad(stereo.astype(np.float32), ((FFT, FFT), (0, 0)))
    frames = (len(padded) - FFT) // HOP + 1
    index = np.arange(FFT) + HOP * np.arange(frames)[:, None]
    spec = np.fft.rfft(padded[index] * window[None, :, None], axis=1).astype(np.complex64)
    hz = np.fft.rfftfreq(FFT, 1.0 / SAMPLE_RATE)
    used = (hz >= LOW_HZ) & (hz <= HIGH_HZ)
    both = spec[:, used].transpose(1, 0, 2)
    x0, x1 = both[..., 0], both[..., 1]
    first, second = _directions(x0, x1)
    h = _unmix(x0, x1, min(first, second), max(first, second))
    det = h[0, 0] * h[1, 1] - h[0, 1] * h[1, 0] + 1e-20
    back = ((h[1, 1] / det, -h[1, 0] / det), (-h[0, 1] / det, h[0, 0] / det))   # [人][耳]
    ears = []                                   # 每个人单独在左右耳里的样子
    for one in (0, 1):
        y = h[one, 0][:, None] * x0 + h[one, 1][:, None] * x1
        ears.append((back[one][0][:, None] * y, back[one][1][:, None] * y))
    power = [np.abs(mine) ** 2 + np.abs(other) ** 2 for mine, other in ears]
    total = power[0] + power[1] + 1e-12
    speech = (hz[used] > 300) & (hz[used] < 6000)
    voices = []
    for one, (mine, other) in enumerate(ears):
        lrms = float(np.sqrt((np.abs(mine[speech]) ** 2).sum()))
        rrms = float(np.sqrt((np.abs(other[speech]) ** 2).sum()))
        out = np.zeros((frames, hz.size), dtype=np.complex64)
        out[:, used] = ((mine + other) / 2 * np.maximum(power[one] / total, FLOOR)).T
        pieces = np.fft.irfft(out, FFT, axis=1).astype(np.float32) * window
        wave = np.zeros(frames * HOP + FFT, dtype=np.float32)
        for i, piece in enumerate(pieces):
            wave[i * HOP:i * HOP + FFT] += piece
        voices.append(Voice((rrms - lrms) / (rrms + lrms + 1e-9), wave[FFT:FFT + size]))
    loud = [float(np.sqrt(np.mean(voice.audio ** 2))) for voice in voices]
    if min(loud) < MIN_RATIO * max(loud) or _one_person(*voices):
        return []
    if min(abs(voice.pan - first) for voice in voices) > OFF_PLACE:
        return []                       # 最响的人不在这两个方向上：他被劈进了两边
    return sorted(voices, key=lambda voice: voice.pan)
