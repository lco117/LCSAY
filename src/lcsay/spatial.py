"""空间音频：从 VRChat 的立体声混音里估「声音在哪边、有多远」。

VRChat 把每个人的声音按 3D 位置做了左右声像和衰减，再混成一路立体声送到扬声器。
我们采集的回环流本来就是立体声，只是以前下混成单声道丢掉了左右差别。这里在下混之前
先量一遍：

- 声像 `pan`：左右声道能量差，-1 全在左、+1 全在右、0 在正前（或正后）。
  同一时刻几个人一起说，量到的是「最响的那个」，所以只在这一句里按能量加权平均，
  不去分离多人——想分的话要靠声纹（那是另一条路）。
- 有没有位置 `placed`：3D 定位过的声音，左右两路总有些不一样；两路几乎完全相同的是没有
  定位的声音（录像里自己的麦克风、平面播放的视频），不该拿它的方向去对名牌。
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
#: 定稿的方位看最后这么多秒人声；实时箭头只看最近这么一点，好跟手
WINDOW_S, LIVE_S = 1.0, 0.25
#: 声像到这么偏就算在画面边上：VRChat 实录里，说话人站在画面右边缘时量到 0.47，
#: 完全在侧面时 0.55～0.7，再偏也只能贴着屏幕边
EDGE_PAN = 0.55
#: 按方位摆字幕时，新的一句和前面哪句的声像差得不到这么多，就还摆在那句的位置。和「两个声音
#: 确实不在一个方向」用同一条线（`voice_split.CLEAR_APART`）：不到这么多多半是谁晃了晃头
SAME_SPOT = 0.15
#: 声像变化小于这个不更新方位，免得站着不动的人箭头也来回晃
PAN_STEP = 0.04
#: 方位跟得多紧（每秒几次）：差得少时慢慢跟，差得越多跟得越快。用实录调的：
#: 站着说话时少晃四成，转头时一样快
FOLLOW_SLOW, FOLLOW_GAIN = 0.4, 12.0
#: 定稿时取这一句结尾再往前这么多秒的方位：切点常落在后一个人刚开口处
END_LEAD_S = 0.2
#: 记住最近这么多次字幕停在哪（一次 64 毫秒，约 40 秒），比一句最长的还长
PAN_KEEP = 640
#: 左右两路之差比中间那份低这么多 dB，就当这个声音没有位置。实录里别人的声音都在 -25 以上，
#: 自己的麦克风在 -35 以下（多半低于 -60）
PLACED_DB = -30.0
#: 一句里人声够这么多秒了，才可能实时标成「远」
FAR_AFTER_S = 0.4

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


def side_of(frames: np.ndarray, channels: int) -> float:
    """左右两路之差的一半的 RMS：两路完全相同就是 0。单声道也是 0。"""
    arr = np.asarray(frames, dtype=np.float32)
    if channels <= 1 or arr.size < channels:
        return 0.0
    grid = arr[:(arr.size // channels) * channels].reshape(-1, channels)
    side = (grid[:, 1] - grid[:, 0]) * 0.5
    return float(np.sqrt(np.mean(side * side)))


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


def screen_place(pan: float) -> float:
    """声像 → 字幕在屏幕上的横向位置：-1 最左、0 正中、+1 最右。"""
    return max(-1.0, min(1.0, pan / EDGE_PAN))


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


class SteadyPan:
    """给字幕用的声像：小晃动滤掉，真的转向马上跟。一句一句用，换句时 `take`。

    采集线程 `update`，识别线程定稿时 `take`，两边会撞上，所以都拿锁。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.shown: float | None = None        # 字幕现在在哪
        self._at = 0.0
        #: (听到第几个采样点, 当时字幕在哪)
        self._past: deque[tuple[int, float]] = deque(maxlen=PAN_KEEP)
        self._from = 0                          # 上一句在第几个采样点结束

    def reset(self) -> None:
        """重新开始听。"""
        with self._lock:
            self.shown = None
            self._past.clear()
            self._from = 0

    def take(self, end: int | None = None, rate: int = 16000) -> float | None:
        """一句说完：给出字幕停在哪，下一句重新开始。这一句没量到返回 None。

        `end`：这一句到第几个采样点为止。定稿总比说完晚，那时后一个人可能已经在说、字幕已经
        挪过去了，所以要回头查说完那一刻在哪。不知道（Edge）就用现在的。
        """
        with self._lock:
            shown, self.shown = self.shown, None
            if end is None:
                return shown
            mine = [(at, pan) for at, pan in self._past if self._from < at <= end]
            self._from = end
            if not mine:
                return None
            early = [pan for at, pan in mine if at <= end - END_LEAD_S * rate]
            return early[-1] if early else mine[0][1]

    def update(self, pan: float, seconds: float, at: int | None = None) -> tuple[bool, float]:
        """量到新的声像、距上次多少秒、现在听到第几个采样点 →（字幕该不该挪, 该在哪）。"""
        with self._lock:
            moved, shown = self._follow(pan, seconds)
            if at is not None:
                self._past.append((at, shown))
            return moved, shown

    def _follow(self, pan: float, seconds: float) -> tuple[bool, float]:
        if self.shown is None:
            self.shown = self._at = pan
            return True, pan
        rate = FOLLOW_SLOW + FOLLOW_GAIN * abs(pan - self._at)
        self._at += (pan - self._at) * (1.0 - math.exp(-2 * math.pi * rate * seconds))
        if abs(self._at - self.shown) < PAN_STEP:
            return False, self.shown
        self.shown = self._at
        return True, self._at


@dataclass(frozen=True)
class SpatialInfo:
    pan: float
    level_db: float
    dist: str
    placed: bool = True        # 有没有 3D 位置


class SpatialTracker:
    """跨线程的小状态：采集线程 `feed`，引擎判过是不是人声后 `commit`，`live` / `take` 读。

    只有判成人声的那些才计入方位：脚步声、音效、音乐在别的方向响时不能把箭头带偏。
    方位只看最近一小段人声：说话中途你转了头，整句平均会左右抵消成「正前方」。
    """

    def __init__(self, floor_db: float = FLOOR_DB) -> None:
        self.floor_db = float(floor_db)
        self._lock = threading.Lock()
        #: 这一句最近 `WINDOW_S` 秒的人声：(时长, 能量, 声像, 电平, 左右之差的能量)
        self._recent: deque[tuple[float, float, float, float, float]] = deque()
        self._stereo = False           # 听到过有位置的声音没有：一直没有就是单声道设备
        self._heard = 0.0              # 这一句已经有多少秒人声
        self._peak_db = -120.0         # 这一句里最响的电平（判距离用，比平均更稳）
        self._voiced = False           # 最近判的那一小段是不是人声
        #: 量过、还没判是不是人声的回调（左, 右, 秒, 差）。没人来判就只留最近一小段
        self._pending: deque[tuple[float, float, float, float]] = deque(maxlen=64)

    def feed(self, left: float, right: float, seconds: float = 1024 / 48000,
             side: float | None = None) -> None:
        """一个回调的左右 RMS、它的时长（各种采集方式一次给的长度不同）和左右之差的 RMS。"""
        with self._lock:
            self._pending.append((left, right, seconds, max(left, right) if side is None else side))

    def commit(self, voiced: bool) -> None:
        """上次到现在量到的这些是不是人声：是才计入方位，不是就丢掉。"""
        with self._lock:
            pending = list(self._pending)
            self._pending.clear()
            self._voiced = voiced
            if not voiced:
                return
            for left, right, seconds, side in pending:
                energy = (left * left + right * right) * 0.5
                level = to_db(math.sqrt(energy))
                if level < self.floor_db:
                    continue
                self._recent.append((seconds, energy, pan_of(left, right), level, side * side))
                self._heard += seconds
                self._peak_db = max(self._peak_db, level)
            total = sum(item[0] for item in self._recent)
            while len(self._recent) > 1 and total - self._recent[0][0] >= WINDOW_S:
                total -= self._recent.popleft()[0]

    def _pan(self, window: float) -> float:
        """最近 `window` 秒人声的声像，按能量加权。"""
        total = weight = taken = 0.0
        for seconds, energy, pan, _level, _side in reversed(self._recent):
            total += pan * energy * seconds
            weight += energy * seconds
            taken += seconds
            if taken >= window:
                break
        return total / weight if weight > 0 else 0.0

    def _placed(self, window: float) -> bool:
        """最近 `window` 秒人声有没有 3D 位置。只有单声道时分不出来，一律算有。"""
        side = weight = taken = 0.0
        for seconds, energy, _pan, _level, apart in reversed(self._recent):
            side += apart * seconds
            weight += energy * seconds
            taken += seconds
            if taken >= window:
                break
        placed = side > weight * 10 ** (PLACED_DB / 10)
        self._stereo = self._stereo or placed
        return placed or not self._stereo

    def live(self, near_db: float = NEAR_DB, far_db: float = FAR_DB) -> SpatialInfo | None:
        """正在说的这会儿；这一刻没人说话返回 None。"""
        with self._lock:
            if not self._voiced or not self._recent:
                return None
            level = max(item[3] for item in self._recent)
            dist = classify(level, near_db, far_db)
            if dist == FAR and self._heard < FAR_AFTER_S:
                dist = MID              # 刚开口时声音还没起来，先别急着说远
            return SpatialInfo(self._pan(LIVE_S), level, dist, self._placed(LIVE_S))

    def take(self, near_db: float = NEAR_DB, far_db: float = FAR_DB) -> SpatialInfo | None:
        """一句说完：方位取最后一小段的，远近看整句最响处；取完清零。没有人声返回 None。"""
        with self._lock:
            if not self._recent:
                return None
            info = SpatialInfo(self._pan(WINDOW_S), self._peak_db,
                               classify(self._peak_db, near_db, far_db), self._placed(WINDOW_S))
            self._clear()
            return info

    def _clear(self) -> None:
        self._recent.clear()
        self._heard = 0.0
        self._peak_db = -120.0

    def reset(self) -> None:
        with self._lock:
            self._clear()
            self._voiced = self._stereo = False
            self._pending.clear()
