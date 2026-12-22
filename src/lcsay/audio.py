"""麦克风采集与重采样。

Windows 上很多设备（尤其 WASAPI）不接受 16 kHz，直接用 16000 打开会报
`Invalid sample rate [PaErrorCode -9997]`。所以统一流程是：
按设备自己的采样率录音，再重采样到 16 kHz 交给 VAD 与 ASR。
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from functools import lru_cache

import numpy as np

from .i18n import tr

TARGET_SR = 16000


def list_devices() -> list[dict]:
    """列出可用输入设备，供设置页下拉框使用。"""
    try:
        import sounddevice as sd

        devices = sd.query_devices()
        default_in = None
        try:
            default_in = sd.default.device[0]
        except Exception:  # noqa: BLE001
            pass
        out: list[dict] = []
        for index, info in enumerate(devices):
            if int(info.get("max_input_channels") or 0) < 1:
                continue
            out.append({
                "index": index,
                "name": str(info.get("name") or tr("设备 {n}", n=index)),
                "hostapi": _hostapi_name(info.get("hostapi")),
                "channels": int(info.get("max_input_channels") or 0),
                "samplerate": float(info.get("default_samplerate") or 0) or 48000.0,
                "default": index == default_in,
            })
        return out
    except Exception:  # noqa: BLE001
        return []


def list_output_devices() -> list[dict]:
    """播放设备。只列默认驱动那一套：同一块声卡在每套驱动里各出现一次，而默认
    那套（MME）会自己重采样，16 kHz 一定打得开。"""
    try:
        import sounddevice as sd

        default_out = int(sd.default.device[1])
        devices = sd.query_devices()
        api = devices[default_out]["hostapi"] if default_out >= 0 else 0
        return [{"index": index, "name": str(info.get("name") or ""),
                 "default": index == default_out}
                for index, info in enumerate(devices)
                if info.get("hostapi") == api and int(info.get("max_output_channels") or 0) > 0]
    except Exception:  # noqa: BLE001
        return []


def _wave_out_names() -> list[str]:
    """MME 的播放设备，按系统**此刻**的编号排。"""
    try:
        import ctypes
        from ctypes import wintypes

        class Caps(ctypes.Structure):
            _fields_ = [("mid", wintypes.WORD), ("pid", wintypes.WORD),
                        ("version", wintypes.UINT), ("name", wintypes.WCHAR * 32),
                        ("formats", wintypes.DWORD), ("channels", wintypes.WORD),
                        ("reserved", wintypes.WORD), ("support", wintypes.DWORD)]

        winmm = ctypes.WinDLL("winmm")
        names = []
        for number in range(int(winmm.waveOutGetNumDevs())):
            caps = Caps()
            failed = winmm.waveOutGetDevCapsW(ctypes.c_size_t(number), ctypes.byref(caps),
                                              ctypes.sizeof(caps))
            names.append("" if failed else str(caps.name))
        return names
    except Exception:  # noqa: BLE001 - 不是 Windows，或者没有声卡
        return []


def live_output_index(name: str) -> int | None:
    """MME 播放设备 `name` 现在该用哪个序号；判断不了返回 None。

    设备列表是启动时拍下的，MME 打开时用的却是系统此刻的编号，而系统总把「默认设备」
    排在第一个：启动之后换过默认设备、插拔过声卡，照旧序号打开的就是另一个设备了。
    """
    now = _wave_out_names()
    if not name or name not in now:
        return None
    try:
        import sounddevice as sd

        api = next(i for i, a in enumerate(sd.query_hostapis()) if a["name"] == "MME")
        slots = [i for i, d in enumerate(sd.query_devices())
                 if d["hostapi"] == api and int(d.get("max_output_channels") or 0) > 0]
    except Exception:  # noqa: BLE001
        return None
    place = now.index(name) + 1                 # 第 0 个是「声音映射器」，不在系统编号里
    return slots[place] if place < len(slots) else None


def _hostapi_name(index) -> str:
    try:
        import sounddevice as sd

        return str(sd.query_hostapis(index).get("name") or "")
    except Exception:  # noqa: BLE001
        return ""


def match_input_device(devices: list[dict], index: int | None, name: str,
                       hostapi: str) -> tuple[int | None, bool]:
    """按保存的**名称**找麦克风：拔插、装卸设备之后序号会挪位。

    返回 (设备序号或 None=系统默认, 是否找到了用户选的那个)。同名多个时优先
    同一驱动，其次原序号；没存名称（老配置、命令行指定）就按序号。
    """
    if not name:
        return (index if index is not None and index >= 0 else None), True
    same = [d for d in devices if d["name"] == name]
    if not same:
        return None, False
    same.sort(key=lambda d: (d["hostapi"] != hostapi, d["index"] != index))
    return int(same[0]["index"]), True


def device_samplerate(device: int | str | None) -> float:
    """取设备默认采样率；查不到就用 48000。"""
    import sounddevice as sd

    try:
        info = sd.query_devices(device, "input")
        rate = float(info.get("default_samplerate") or 0)
        return rate if rate > 0 else 48000.0
    except Exception:  # noqa: BLE001
        return 48000.0


def find_working_samplerate(device: int | str | None, candidates: list[int] | None = None) -> int:
    """挑一个设备真正能打开的采样率。"""
    import sounddevice as sd

    if candidates is None:
        candidates = [TARGET_SR, 48000, 44100, 32000, 22050]
    for rate in candidates:
        try:
            sd.check_input_settings(device=device, samplerate=rate, channels=1, dtype="float32")
            return rate
        except Exception:  # noqa: BLE001
            continue
    return int(device_samplerate(device)) or 48000


class StreamResampler:
    """分块流式重采样（线性插值，带跨块状态）。

    为什么不能直接对每块调 `resample()`：整段用的一次性函数每块都会重新起相位，
    块边界会出现跳变（听感是轻微"咔哒"/毛刺）。这里记住"下一个输出点在输入流里的
    绝对位置"，块与块之间天然连续。
    """

    def __init__(self, src_sr: int, dst_sr: int) -> None:
        self.src_sr = int(src_sr)
        self.dst_sr = int(dst_sr)
        self.step = self.src_sr / float(self.dst_sr or 1)
        self._buf = np.zeros(0, dtype=np.float32)
        self._i0 = 0
        self._t = 0.0

    @property
    def ratio(self) -> float:
        return self.dst_sr / float(self.src_sr or 1)

    def process(self, x) -> np.ndarray:
        x = np.asarray(x, dtype=np.float32).reshape(-1)
        if self.src_sr == self.dst_sr:
            return x
        if x.size == 0:
            return np.zeros(0, dtype=np.float32)
        buf = np.concatenate([self._buf, x]) if self._buf.size else x
        pos = self._t - self._i0
        last = buf.size - 1
        if pos >= last:
            self._buf = buf
            return np.zeros(0, dtype=np.float32)
        idx = np.arange(pos, last, self.step)
        if idx.size == 0:
            self._buf = buf
            return np.zeros(0, dtype=np.float32)
        i = np.floor(idx).astype(np.int64)
        frac = (idx - i).astype(np.float32)
        out = buf[i] * (1.0 - frac) + buf[i + 1] * frac
        self._t += idx.size * self.step
        keep = math.floor(self._t - self._i0)
        keep = max(0, min(keep, buf.size))
        self._buf = buf[keep:].copy()
        self._i0 += keep
        return out.astype(np.float32, copy=False)


def resample(x: np.ndarray, src_sr: int, dst_sr: int = TARGET_SR) -> np.ndarray:
    """线性插值重采样；只有**真正的降采样**才做抗混叠低通。

    历史坑：曾经用 gcd 归一化后的分母当"抽取因子"定移动平均长度，
    44.1 kHz → 48 kHz 得到 147 点平均，截止频率约 300 Hz，语音变成"闷响"。
    低通长度只跟 src/dst 的比值有关，与 gcd 无关。
    """
    x = np.asarray(x, dtype=np.float32).reshape(-1)
    if src_sr == dst_sr or x.size == 0:
        return x
    src_sr, dst_sr = int(src_sr), int(dst_sr)

    if src_sr > dst_sr:
        n = max(2, round(src_sr / dst_sr))
        if x.size > n:
            kernel = np.ones(n, dtype=np.float32) / n
            x = np.convolve(x, kernel, mode="same").astype(np.float32)

    n_out = round(x.size * dst_sr / src_sr)
    if n_out <= 0:
        return np.zeros(0, dtype=np.float32)
    src_idx = np.arange(x.size, dtype=np.float64)
    dst_idx = np.arange(n_out, dtype=np.float64) * (src_sr / dst_sr)
    return np.interp(dst_idx, src_idx, x).astype(np.float32)


def record(device: int | str | None, seconds: float, target_sr: int = TARGET_SR):
    """录一段音并返回 (16 kHz float32, 实际采样率, 实际耗时)。"""
    import sounddevice as sd

    rate = find_working_samplerate(device)
    frames = int(seconds * rate)
    data = sd.rec(frames, samplerate=rate, channels=1, dtype="float32",
                  device=device, blocking=True)
    pcm = np.asarray(data, dtype=np.float32).reshape(-1)
    return resample(pcm, rate, target_sr), rate, seconds


class MicStream:
    """按设备原生采样率采集，回调里统一重采样成 16 kHz。"""

    def __init__(
        self,
        device: int | str | None,
        on_chunk: Callable[[np.ndarray], None],
        blocksize_16k: int = 1024,
        target_sr: int = TARGET_SR,
    ) -> None:
        import sounddevice as sd

        self.device = device
        self.on_chunk = on_chunk
        self.target_sr = target_sr
        self.native_sr = find_working_samplerate(device)
        self.block_native = max(256, round(blocksize_16k * self.native_sr / target_sr))
        self._stream = sd.InputStream(
            samplerate=self.native_sr,
            channels=1,
            dtype="float32",
            blocksize=self.block_native,
            device=device,
            callback=self._callback,
        )

    def _callback(self, indata, frames, time_info, status) -> None:
        pcm = indata[:, 0].copy()
        if self.native_sr != self.target_sr:
            pcm = resample(pcm, self.native_sr, self.target_sr)
        self.on_chunk(pcm)

    def start(self) -> None:
        self._stream.start()

    def stop(self) -> None:
        try:
            self._stream.stop()
        finally:
            self._stream.close()

    def __enter__(self) -> MicStream:
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()


def levels(pcm: np.ndarray) -> tuple[float, float]:
    """返回 (峰值, RMS)，取值 0..1。"""
    x = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if x.size == 0:
        return 0.0, 0.0
    return float(np.max(np.abs(x))), float(np.sqrt(np.mean(x ** 2)))


def level_ratio(rms: float) -> float:
    """RMS → 0..1 显示比例：-70 dB 为 0，-20 dB 为满。

    区间比标准 VU 宽：很多 USB/板载麦克风在 Windows 默认增益下正常说话只有
    -50 ~ -35 dB，用 -60 ~ -10 dB 的话电平条几乎不动，会被当成没信号。
    """
    if rms <= 0:
        return 0.0
    db = 20.0 * float(np.log10(rms))
    return max(0.0, min(1.0, (db + 70.0) / 50.0))


class MicGate:
    """麦克风音量阈值（类似 VRChat）：低于阈值的块当静音，不送识别。

    外放时麦克风会拾到喇叭的声音；把阈值调到「比自己说话低、比喇叭声高」就只收自己。
    越过阈值立刻放行；之后 `hold_ms` 内即使又掉下去也继续放行，免得字中间的小停顿、
    字尾的轻声被截断。阈值用的是界面电平条同一把 dB 尺（-70 ~ -20 dB）。
    """

    def __init__(self, hold_ms: float = 250.0) -> None:
        self.hold_ms = hold_ms
        self._left = 0.0

    def reset(self) -> None:
        self._left = 0.0

    def passes(self, rms: float, threshold_db: float, dur_ms: float) -> bool:
        db = 20.0 * float(np.log10(rms)) if rms > 0 else -200.0
        if db >= threshold_db:
            self._left = self.hold_ms
            return True
        if self._left > 0:
            self._left -= dur_ms
            return True
        return False


#: 界面频谱的柱数与频率范围（对数分段，覆盖人声）
SPECTRUM_BANDS = 14
SPECTRUM_LOW_HZ, SPECTRUM_HIGH_HZ = 80.0, 7500.0
#: 频段能量（dB）到柱高 0..1 的映射区间
SPECTRUM_FLOOR_DB, SPECTRUM_TOP_DB = -74.0, -34.0
#: 人声能量越往高频越低：这个频率以上每个八度补这么多 dB，高频柱子才看得见
SPECTRUM_TILT_DB, SPECTRUM_TILT_HZ = 2.5, 500.0


@lru_cache(maxsize=8)
def _spectrum_plan(size: int, sample_rate: int,
                   bands: int) -> tuple[np.ndarray, float, np.ndarray, np.ndarray]:
    """只跟块长有关的部分算一次：窗、归一系数、各频段的频点边界与高频补偿。"""
    window = np.hanning(size)
    # 归一化到「各频点能量之和 = 均方值」，量程就和 level_ratio 用的 dB 是同一把尺
    scale = 2.0 / (size * float(np.sum(window ** 2)))
    step = sample_rate / size
    edges = np.geomspace(SPECTRUM_LOW_HZ, min(SPECTRUM_HIGH_HZ, sample_rate / 2), bands + 1)
    bins = [max(1, round(float(edges[0]) / step))]
    for edge in edges[1:]:
        bins.append(max(bins[-1] + 1, round(float(edge) / step)))     # 低频段至少占一个频点
    centers = np.sqrt(edges[:-1] * edges[1:])
    tilt = SPECTRUM_TILT_DB * np.maximum(0.0, np.log2(centers / SPECTRUM_TILT_HZ))
    return window, scale, np.array(bins), tilt


def spectrum(pcm: np.ndarray, sample_rate: int = TARGET_SR,
             bands: int = SPECTRUM_BANDS) -> list[float]:
    """一块音频的频谱：`bands` 个对数频段各自的柱高（0..1），低频在前。"""
    x = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if x.size < 256:
        return [0.0] * bands
    window, scale, bins, tilt = _spectrum_plan(x.size, sample_rate, bands)
    power = np.abs(np.fft.rfft(x * window)) ** 2 * scale
    energy = np.add.reduceat(power[:bins[-1]], bins[:-1])
    db = 10.0 * np.log10(np.maximum(energy, 1e-12)) + tilt
    ratio = (db - SPECTRUM_FLOOR_DB) / (SPECTRUM_TOP_DB - SPECTRUM_FLOOR_DB)
    return [round(float(v), 3) for v in np.clip(ratio, 0.0, 1.0)]


class AudioRing:
    """保留最近若干秒音频的环形缓冲。所有读取都返回拷贝。"""

    def __init__(self, max_seconds: float = 20.0, sample_rate: int = TARGET_SR) -> None:
        self.sample_rate = sample_rate
        self.max_samples = int(max_seconds * sample_rate)
        self._chunks: list[np.ndarray] = []
        self._samples = 0
        self._total = 0
        self._lock = threading.Lock()

    def push(self, chunk: np.ndarray) -> None:
        x = np.asarray(chunk, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return
        with self._lock:
            self._chunks.append(x)
            self._samples += x.size
            self._total += x.size
            while self._samples > self.max_samples and self._chunks:
                removed = self._chunks.pop(0)
                self._samples -= removed.size

    @property
    def total(self) -> int:
        with self._lock:
            return self._total

    def clear(self) -> None:
        with self._lock:
            self._chunks.clear()
            self._samples = 0

    def last(self, seconds: float) -> np.ndarray:
        with self._lock:
            want = int(seconds * self.sample_rate)
            if want <= 0 or self._samples == 0:
                return np.zeros(0, dtype=np.float32)
            picked: list[np.ndarray] = []
            got = 0
            for chunk in reversed(self._chunks):
                picked.append(chunk)
                got += chunk.size
                if got >= want:
                    break
            data = (np.concatenate(list(reversed(picked))) if picked
                    else np.zeros(0, dtype=np.float32))
        return data[-want:] if data.size > want else data

    def since(self, mark: int) -> np.ndarray:
        """取从 mark（total 的某个快照）到现在的音频。"""
        with self._lock:
            available = self._total - mark
            if available <= 0 or self._samples == 0:
                return np.zeros(0, dtype=np.float32)
            want = min(available, self._samples)
            picked: list[np.ndarray] = []
            got = 0
            for chunk in reversed(self._chunks):
                picked.append(chunk)
                got += chunk.size
                if got >= want:
                    break
            data = (np.concatenate(list(reversed(picked))) if picked
                    else np.zeros(0, dtype=np.float32))
        return data[-want:]
