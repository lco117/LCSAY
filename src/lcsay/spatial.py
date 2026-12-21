"""空间音频：从 VRChat 的立体声混音里估「声音在哪边、有多远」。

VRChat 把每个人的声音按 3D 位置做了左右声像和衰减，再混成一路立体声送到扬声器。
我们采集的回环流本来就是立体声，只是以前下混成单声道丢掉了左右差别。这里在下混之前
先量一遍：

- 声像 `pan`：左右声道能量差，-1 全在左、+1 全在右、0 在正前（或正后）。
  同一时刻几个人一起说，量到的是「最响的那个」，所以只在这一句里按能量加权平均，
  不去分离多人——想分的话要靠声纹（那是另一条路）。
- 距离 `dist`：回环电平（dBFS）。VRChat 的语音随距离衰减，离得远声音就小，
  所以电平能粗略分成近 / 中 / 远三档。绝对值和对方麦克风、系统音量有关，
  阈值给用户调，默认只是个起点。
- 远处的声音可以直接不识别（`far_skip`）：省算力，也少认出一堆听不清的碎话。

只用 numpy，计算量是每个回调几次求和，开着也不会拖慢采集线程。
"""

from __future__ import annotations

import math
import threading
from collections import deque
from dataclasses import dataclass

import numpy as np

#: 低于这个电平（dBFS，RMS）算没人说话，不参与声像统计
FLOOR_DB = -65.0
#: 默认的距离档分界（dBFS）：高于 NEAR_DB 是近，低于 FAR_DB 是远
NEAR_DB = -32.0
FAR_DB = -46.0
#: 声像小于这个当「正前方」，不画箭头偏向
CENTER_BAND = 0.12
#: 电平的平滑（每个回调一次）；越大越跟手
LEVEL_ALPHA = 0.35

NEAR, MID, FAR = "near", "mid", "far"


def to_db(rms: float) -> float:
    return 20.0 * math.log10(max(float(rms), 1e-7))


def stereo_split(frames: np.ndarray, channels: int) -> tuple[float, float]:
    """交错的多声道采样 → 左、右两路的 RMS。单声道两边相同；多声道只看前两路（同 `downmix`）。"""
    arr = np.asarray(frames, dtype=np.float32)
    if channels <= 1 or arr.size < channels:
        rms = float(np.sqrt(np.mean(arr * arr))) if arr.size else 0.0
        return rms, rms
    usable = (arr.size // channels) * channels
    grid = arr[:usable].reshape(-1, channels)
    left, right = grid[:, 0], grid[:, 1]
    return (float(np.sqrt(np.mean(left * left))), float(np.sqrt(np.mean(right * right))))


def pan_of(left: float, right: float) -> float:
    """左右 RMS → 声像 [-1, 1]。用振幅比而不是相减后归一，两边都有声时不会被夸大。"""
    total = left + right
    if total <= 1e-9:
        return 0.0
    return max(-1.0, min(1.0, (right - left) / total))


def classify(level_db: float, near_db: float = NEAR_DB, far_db: float = FAR_DB) -> str:
    if level_db >= near_db:
        return NEAR
    if level_db <= far_db:
        return FAR
    return MID


def arrow(pan: float | None, dist: str = "") -> str:
    """声像 → 字幕前面的方位记号。偏得越多箭头越多；正前方用 ◆；远处加「·」。"""
    if pan is None:
        return ""
    mag = abs(pan)
    if mag < CENTER_BAND:
        mark = "◆"
    elif pan < 0:
        mark = "◀" if mag < 0.45 else "◀◀" if mag < 0.8 else "◀◀◀"
    else:
        mark = "▶" if mag < 0.45 else "▶▶" if mag < 0.8 else "▶▶▶"
    if dist == FAR:
        mark = f"({mark})"
    return mark


@dataclass(frozen=True)
class SpatialInfo:
    pan: float
    level_db: float
    dist: str


class SpatialTracker:
    """跨线程的小状态：采集线程 `feed`，引擎判过是不是人声后 `commit`，`live` / `take` 读。

    只有判成人声的那些才计入方位：脚步声、音效、音乐在别的方向响时不能把箭头带偏。
    """

    def __init__(self, floor_db: float = FLOOR_DB) -> None:
        self.floor_db = float(floor_db)
        self._lock = threading.Lock()
        self._level = -120.0           # 平滑后的瞬时电平（dBFS），含静音
        self._live_pan = 0.0           # 短时平滑的声像（给「正在说」的实时箭头）
        self._sum_pan = 0.0            # 这一句里按能量加权的声像累计
        self._sum_w = 0.0
        self._peak_db = -120.0         # 这一句里最响的电平（判距离用，比平均更稳）
        self.stereo = False            # 见过真正的双声道信号
        #: 量过、还没判是不是人声的回调（左, 右）。没人来判就只留最近一小段
        self._pending: deque[tuple[float, float]] = deque(maxlen=64)

    @property
    def level_db(self) -> float:
        return self._level

    def feed(self, left: float, right: float) -> None:
        """一个回调的左右 RMS。"""
        energy = (left * left + right * right) * 0.5
        level = to_db(math.sqrt(energy))
        with self._lock:
            self._level += LEVEL_ALPHA * (level - self._level)
            if abs(left - right) > 1e-6:
                self.stereo = True
            self._pending.append((left, right))

    def commit(self, voiced: bool) -> None:
        """上次到现在量到的这些是不是人声：是才计入方位，不是就丢掉。"""
        with self._lock:
            pending = list(self._pending)
            self._pending.clear()
            if not voiced:
                return
            for left, right in pending:
                energy = (left * left + right * right) * 0.5
                level = to_db(math.sqrt(energy))
                if level < self.floor_db:
                    continue
                pan = pan_of(left, right)
                self._live_pan += 0.25 * (pan - self._live_pan)
                self._sum_pan += pan * energy
                self._sum_w += energy
                self._peak_db = max(self._peak_db, level)

    def live(self, near_db: float = NEAR_DB, far_db: float = FAR_DB) -> SpatialInfo | None:
        """正在说的这会儿：没声音（低于底噪）返回 None。"""
        with self._lock:
            if self._level < self.floor_db or not self._sum_w:
                return None
            return SpatialInfo(self._live_pan, self._level, classify(self._level, near_db, far_db))

    def take(self, near_db: float = NEAR_DB, far_db: float = FAR_DB) -> SpatialInfo | None:
        """一句说完：取这一句的汇总并清零。整句没有过有效声音返回 None。"""
        with self._lock:
            weight, total, peak = self._sum_w, self._sum_pan, self._peak_db
            self._sum_pan = self._sum_w = 0.0
            self._peak_db = -120.0
        if weight <= 0:
            return None
        return SpatialInfo(total / weight, peak, classify(peak, near_db, far_db))

    def reset(self) -> None:
        with self._lock:
            self._sum_pan = self._sum_w = 0.0
            self._peak_db = -120.0
            self._live_pan = 0.0
            self._pending.clear()
