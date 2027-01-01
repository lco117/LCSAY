"""第二路采集：默认播放设备的输出（WASAPI 回环）。

为什么不用 sounddevice：PortAudio 官方从未合并 WASAPI 回环的设备枚举，
`sounddevice.WasapiSettings` 只有 exclusive / auto_convert / explicit_sample_format
三个参数，拿不到"正在播放的声音"。所以这条路走 PyAudioWPatch（PyAudio 的 fork，
带 `get_loopback_device_info_generator()`）。

为什么不做成"驱动可选"：回环只在 WASAPI 下存在，没有 MME / DirectSound / WDM-KS
的对应物。界面上因此只给一个播放设备选择，不给驱动下拉。

两条后端，优先级如下：
  1. PyAudioWPatch 的真回环（默认输出设备的 loopback）——用户零配置；
  2. 没装 PyAudioWPatch 时退回 sounddevice 找"物理混音设备"
     （CABLE Output / Stereo Mix / VoiceMeeter / 立体声混音）。
     这条路要用户自己装虚拟声卡或开立体声混音，但至少不会功能全废。

上游契约与 `audio.MicStream` 一致：`__init__(device, on_chunk, blocksize_16k, target_sr)`
+ `start()` / `stop()`，回调送出的永远是 1024 点、16 kHz、单声道、float32 的块。
下游的 VAD、电平、字幕都假设这个块长，所以切块逻辑放在这一层，不往下传。

一个必须处理的现实问题：默认播放设备会变（拔耳机、切 HDMI、开虚拟声卡）。
回环流的 device index 随之失效，表现为"采集还在跑但永远静音"。所以
`DefaultDeviceWatcher` 每两秒问一次 Windows 默认输出设备的 ID，变了就通知上层重建。
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import numpy as np

from .audio import TARGET_SR, StreamResampler
from .i18n import tr

log = logging.getLogger("audio_loop")

#: 名字里带这些词的输入设备，通常是"某个输出的副本"，可以当系统混音用。
MIX_HINTS = (
    "cable output", "voicemeeter", "stereo mix", "立体声混音", "what u hear",
    "wave out mix", "混音", "loopback", "pc speaker", "monitor of",
)

#: PortAudio 的初始化 / 销毁不是线程安全的：设备扫描在后台线程里跑，
#: 可能正撞上采集流在开或关，建销实例一律串行
_PA_LOCK = threading.RLock()


@dataclass(frozen=True)
class LoopDevice:
    """一条可用于采集扬声器通道的输入设备。"""

    index: int
    name: str
    channels: int
    samplerate: int
    is_loopback: bool = False
    hostapi: str = ""
    source: str = ""            # Linux：录它要打开的源的名字，非空就走 pactl / parec


def _on_pulse() -> bool:
    """Linux 上走 PulseAudio / PipeWire，见 `linux/pulse.py`。"""
    if sys.platform != "linux":
        return False
    from .linux import pulse

    return pulse.available()


def _pulse_devices() -> tuple[str, list[LoopDevice]]:
    from .linux import pulse

    name, sinks = pulse.sinks()
    return name, [LoopDevice(index, sink.label, pulse.CHANNELS, pulse.RATE, True, "PulseAudio",
                             sink.monitor) for index, sink in enumerate(sinks)]


def _looks_like_mix(name: str) -> bool:
    low = (name or "").lower()
    return any(hint in low for hint in MIX_HINTS)


def pick_device(devices: list[LoopDevice], default_output: str,
                preferred: str = "") -> LoopDevice | None:
    """从候选里挑一条设备。纯函数，方便单测。

    顺序：用户上次选的名字 → 与默认输出同名的回环 → 名字像混音设备的 →
    `None`（调用方决定是否报错）。不做"随便挑第一个"，因为挑错设备会静默录到
    麦克风，用户会以为"扬声器通道在识别我说话"。
    """
    if not devices:
        return None
    wanted = (preferred or "").strip().lower()
    if wanted:
        for dev in devices:
            if dev.name.strip().lower() == wanted:
                return dev
        for dev in devices:
            if wanted in dev.name.strip().lower():
                return dev          # 换过设备名（多出 "(2)" 之类）也认
    out = (default_output or "").strip().lower()
    if out:
        for dev in devices:
            if out and out in dev.name.strip().lower():
                return dev
    for dev in devices:
        if _looks_like_mix(dev.name):
            return dev
    return None


def chunk_stream(pcm: np.ndarray, buf: np.ndarray, size: int):
    """把不定长的重采样结果切成固定 `size` 的块。

    返回 (块列表, 剩余缓冲)。块长固定是下游的硬约定：电平条、字幕窗口、
    VAD 的帧长都按 1024 点算，抖动会让它们全部重新对齐。
    """
    data = np.concatenate([buf, pcm]) if buf.size else np.asarray(pcm, dtype=np.float32)
    if data.size < size:
        return [], data
    count = data.size // size
    head = data[: count * size].reshape(count, size)
    return [head[i].copy() for i in range(count)], data[count * size:].copy()


def downmix(frames: np.ndarray, channels: int) -> np.ndarray:
    """多声道下混。取前两路平均：只取第 0 路会丢掉对侧的声音，而把 16 通道
    整排平均会把音量摊成八分之一（MME 下的虚拟声卡就是 16 通道，只有前两路有信号）。
    """
    arr = np.asarray(frames, dtype=np.float32)
    if channels <= 1:
        return arr.reshape(-1)
    used = min(int(channels), 2)
    return arr.reshape(-1, channels)[:, :used].mean(axis=1)


# ---------- 设备枚举 ----------

def _pyaudio():
    try:
        import pyaudiowpatch as pa_mod
    except Exception:                    # 没装 / DLL 缺失都走回退  # noqa: BLE001
        return None
    return pa_mod


@contextmanager
def _pa_session(pa_mod) -> Iterator:
    """临时开一个 PyAudio 实例（建它会扫一遍全部声卡，几百毫秒），用完销毁。"""
    with _PA_LOCK:
        pa = pa_mod.PyAudio()
        try:
            yield pa
        finally:
            try:
                pa.terminate()
            except Exception:  # noqa: BLE001
                pass


def _loopbacks(pa) -> list[LoopDevice]:
    out: list[LoopDevice] = []
    try:
        for info in pa.get_loopback_device_info_generator():
            out.append(LoopDevice(
                index=int(info["index"]),
                name=str(info.get("name") or ""),
                channels=max(1, int(info.get("maxInputChannels") or 1)),
                samplerate=int(float(info.get("defaultSampleRate") or 0) or 48000),
                is_loopback=True,
                hostapi="Windows WASAPI",
            ))
    except Exception as exc:  # noqa: BLE001
        log.info("枚举 WASAPI 回环设备失败：%s", exc)
    return out


def list_loopback_devices() -> list[LoopDevice]:
    """PyAudioWPatch 的真回环设备（WASAPI 默认输出的 loopback）。"""
    if _on_pulse():
        return _pulse_devices()[1]
    pa_mod = _pyaudio()
    if pa_mod is None:
        return []
    try:
        with _pa_session(pa_mod) as pa:
            return _loopbacks(pa)
    except Exception as exc:  # noqa: BLE001
        log.info("枚举 WASAPI 回环设备失败：%s", exc)
        return []


def list_mix_devices() -> list[LoopDevice]:
    """sounddevice 看到的"像系统混音"的输入设备（回环不可用时的退路）。"""
    try:
        import sounddevice as sd
    except Exception:  # noqa: BLE001
        return []
    out: list[LoopDevice] = []
    try:
        for index, info in enumerate(sd.query_devices()):
            if int(info.get("max_input_channels") or 0) < 1:
                continue
            name = str(info.get("name") or "")
            if not _looks_like_mix(name):
                continue
            try:
                hostapi = str(sd.query_hostapis(info["hostapi"]).get("name") or "")
            except Exception:  # noqa: BLE001
                hostapi = ""
            out.append(LoopDevice(
                index=index,
                name=name,
                channels=max(1, int(info["max_input_channels"])),
                samplerate=int(float(info.get("default_samplerate") or 0) or 48000),
                hostapi=hostapi,
            ))
    except Exception as exc:  # noqa: BLE001
        log.info("枚举混音设备失败：%s", exc)

    def rank(dev: LoopDevice) -> tuple:
        # WASAPI 排最前：同样一条虚拟线，WASAPI 版是真正的两声道 48 kHz；
        # MME 版常被摊成 16 通道 44.1 kHz，下混后音量与延迟都不稳。
        api = dev.hostapi.lower()
        api_rank = 0 if "wasapi" in api else (1 if "directsound" in api else 2)
        return (api_rank, 0 if dev.channels <= 2 else 1, dev.index)

    return sorted(out, key=rank)


def _wasapi_default_name(pa, pa_mod) -> str:
    try:
        wasapi = pa.get_host_api_info_by_type(pa_mod.paWASAPI)
        info = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        return str(info.get("name") or "")
    except Exception:  # noqa: BLE001
        return ""


def _sd_default_name() -> str:
    try:
        import sounddevice as sd

        info = sd.query_devices(kind="output")
        return str(info.get("name") or "")
    except Exception:  # noqa: BLE001
        return ""


def default_output_name() -> str:
    """当前默认播放设备的名字。优先问 PyAudio 的 WASAPI，退回 sounddevice。"""
    if _on_pulse():
        return _pulse_devices()[0]
    pa_mod = _pyaudio()
    if pa_mod is not None:
        try:
            with _pa_session(pa_mod) as pa:
                name = _wasapi_default_name(pa, pa_mod)
            if name:
                return name
        except Exception:  # noqa: BLE001
            pass
    return _sd_default_name()


def scan_devices() -> tuple[str, list[LoopDevice]]:
    """(默认输出名, 全部可监听的设备)。只建一个 PyAudio 实例，比分开问两次快一半。

    仍要几百毫秒，别在界面线程里调。
    """
    if _on_pulse():
        return _pulse_devices()
    name, loops = "", []
    pa_mod = _pyaudio()
    if pa_mod is not None:
        try:
            with _pa_session(pa_mod) as pa:
                name, loops = _wasapi_default_name(pa, pa_mod), _loopbacks(pa)
        except Exception as exc:  # noqa: BLE001
            log.info("枚举 WASAPI 回环设备失败：%s", exc)
    return name or _sd_default_name(), loops + list_mix_devices()


def find_device(preferred: str = "") -> tuple[LoopDevice | None, str]:
    """挑一条能用的设备。返回 (设备, 后端标签)，标签用于界面显示与日志。"""
    if _on_pulse():
        name, sinks = _pulse_devices()
        return pick_device(sinks, name, preferred), "pulse"
    loops = list_loopback_devices()
    if loops:
        dev = pick_device(loops, default_output_name(), preferred)
        if dev is not None:
            return dev, "wasapi"
    mixes = list_mix_devices()
    if mixes:
        dev = pick_device(mixes, default_output_name(), preferred)
        if dev is not None:
            return dev, "mix"
    return None, ""


def default_output_id() -> str:
    """默认播放设备的端点 ID，直接问 Windows Core Audio。拿不到返回空串。

    不能靠 PortAudio 发现切换：它只在初始化时扫一遍设备，采集流开着的时候
    新建的 PyAudio 实例看到的还是旧列表。
    """
    if _on_pulse():
        from .linux import pulse

        return pulse.default_sink()
    if os.name != "nt":
        return ""
    try:
        import ctypes

        class Guid(ctypes.Structure):
            _fields_ = [("data", ctypes.c_ubyte * 16)]

        ole32 = ctypes.OleDLL("ole32")

        def guid(text: str) -> Guid:
            value = Guid()
            ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(value))
            return value

        def method(obj, index: int, *argtypes):
            table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            call = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(table[index])
            return lambda *args: call(obj, *args)

        started = ctypes.windll.ole32.CoInitializeEx(None, 0) in (0, 1)
        try:
            enumerator, device = ctypes.c_void_p(), ctypes.c_void_p()
            ole32.CoCreateInstance(
                ctypes.byref(guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")), None, 23,
                ctypes.byref(guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")),
                ctypes.byref(enumerator))
            try:
                # IMMDeviceEnumerator::GetDefaultAudioEndpoint(eRender, eConsole)
                if method(enumerator, 4, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)(
                        0, 0, ctypes.byref(device)) != 0:
                    return ""
                try:
                    text = ctypes.c_void_p()
                    if method(device, 5, ctypes.c_void_p)(ctypes.byref(text)) != 0:
                        return ""
                    try:
                        return ctypes.wstring_at(text)
                    finally:
                        ctypes.windll.ole32.CoTaskMemFree(text)
                finally:
                    method(device, 2)()
            finally:
                method(enumerator, 2)()
        finally:
            if started:
                ctypes.windll.ole32.CoUninitialize()
    except Exception as exc:  # noqa: BLE001
        log.debug("查默认播放设备失败：%s", exc)
        return ""


def _output_key() -> str:
    return default_output_id() or default_output_name()


class SilenceFiller:
    """回环在系统没有声音时**完全不回调**（实测），下游就永远等不到静音，
    最后一句定不了稿。这里按实时节奏补静音块，补够 `max_s` 秒就停。"""

    def __init__(self, emit: Callable[[np.ndarray], None], block: int, rate: int,
                 idle_s: float = 0.25, max_s: float = 3.0) -> None:
        self._emit = emit
        self._block = int(block)
        self._step = self._block / float(rate)
        self.idle_s = idle_s
        self.max_s = max_s
        self._real_at: float | None = None
        self._next: float | None = None
        self._sent = 0

    def mark(self, now: float) -> None:
        """收到了一块真数据。"""
        self._real_at, self._next, self._sent = now, None, 0

    def tick(self, now: float) -> None:
        if self._real_at is None or now - self._real_at < self.idle_s:
            return
        if self._next is None:
            self._next = self._real_at + self.idle_s
        while self._next <= now and self._sent * self._step < self.max_s:
            self._sent += 1
            self._next += self._step
            self._emit(np.zeros(self._block, dtype=np.float32))


# ---------- 采集流 ----------

def _backend_of(device: LoopDevice) -> str:
    return "pulse" if device.source else "wasapi" if device.is_loopback else "mix"


class LoopbackStream:
    """扬声器通道 → 16 kHz 单声道 float32，契约同 `audio.MicStream`。

    `device` 是 LoopDevice，或 -1 / None 表示自动挑。
    """

    def __init__(self, device, on_chunk: Callable[[np.ndarray], None],
                 blocksize_16k: int = 1024, target_sr: int = TARGET_SR,
                 preferred_name: str = "") -> None:
        self.on_chunk = on_chunk
        self.block = int(blocksize_16k)
        self.target_sr = int(target_sr)
        self.error = ""
        self.backend = ""

        dev: LoopDevice | None = None
        if isinstance(device, LoopDevice):
            dev, self.backend = device, _backend_of(device)
        else:
            index = int(device) if isinstance(device, int) else -1
            if index >= 0:
                for cand in list_loopback_devices() + list_mix_devices():
                    if cand.index == index:
                        dev = cand
                        self.backend = _backend_of(cand)
                        break
            if dev is None:
                dev, self.backend = find_device(preferred_name)
        if dev is None and sys.platform == "linux":
            raise RuntimeError(tr("找不到播放设备。要用系统里的 pactl 和 parec，没有就装 pulseaudio-utils（Arch 上是 libpulse）"))  # noqa: E501
        if dev is None:
            raise RuntimeError("找不到可用的扬声器设备（未安装 PyAudioWPatch，也没有立体声混音）")

        self.device = dev
        self.native_sr = int(dev.samplerate or 48000)
        self.channels = int(dev.channels or 1)
        self._res = StreamResampler(self.native_sr, self.target_sr)
        self._buf = np.zeros(0, dtype=np.float32)
        self._stream = None
        self._emit_lock = threading.Lock()
        self._filler = SilenceFiller(lambda chunk: self.on_chunk(chunk), self.block,
                                     self.target_sr)
        self._closing = threading.Event()
        self._filler_thread: threading.Thread | None = None
        self._pulse_thread: threading.Thread | None = None
        #: 下混之前量一遍左右声道（空间音频用）；由引擎在 start() 前挂上，没挂就不量
        self.spatial = None
        #: 另存一份左右声道（按方向分人用），见 voice_split.StereoTap；没挂就不存
        self.tap = None

        if self.backend == "wasapi":
            self._open_wasapi()
        elif self.backend == "mix":
            self._open_sounddevice()

    # -- 真回环 --
    def _open_wasapi(self) -> None:
        pa_mod = _pyaudio()
        if pa_mod is None:
            raise RuntimeError("PyAudioWPatch 不可用，无法打开回环流")
        need = max(256, int(self.block * self.native_sr / self.target_sr))
        with _PA_LOCK:
            self._pa = pa_mod.PyAudio()
            self._stream = self._pa.open(
                format=pa_mod.paFloat32,
                channels=self.channels,
                rate=self.native_sr,
                input=True,
                input_device_index=int(self.device.index),
                frames_per_buffer=need,
                stream_callback=self._wasapi_callback,
            )

    def _wasapi_callback(self, in_data, frame_count, time_info, status):
        pa_mod = _pyaudio()
        try:
            raw = np.frombuffer(in_data, dtype=np.float32)
            self._measure(raw)
            self._emit(downmix(raw, self.channels))
        except Exception as exc:            # 回调里绝不能抛：抛一次流就断  # noqa: BLE001
            self.error = str(exc)
        return (None, pa_mod.paContinue if pa_mod else 0)

    # -- Linux --
    def _run_pulse(self) -> None:
        """录音线程：设备拔了、声音服务重启时每秒重试一次。"""
        from .linux import pulse

        while not self._closing.is_set():
            try:
                pulse.record(self.device.source, self._pulse_packet, self._closing)
            except Exception as exc:  # noqa: BLE001
                if str(exc) != self.error:
                    log.warning("录 %s 断了：%s", self.device.name, exc)
                self.error = str(exc)
            self._closing.wait(1.0)

    def _pulse_packet(self, raw: np.ndarray) -> None:
        self.error = ""
        self._measure(raw)
        self._emit(downmix(raw, self.channels))

    # -- 混音设备退路 --
    def _open_sounddevice(self) -> None:
        import sounddevice as sd

        need = max(256, int(self.block * self.native_sr / self.target_sr))
        self._stream = sd.InputStream(
            samplerate=self.native_sr,
            channels=self.channels,
            dtype="float32",
            blocksize=need,
            device=int(self.device.index),
            callback=self._sd_callback,
        )

    def _sd_callback(self, indata, frames, time_info, status) -> None:
        try:
            self._measure(indata)
            self._emit(downmix(indata, self.channels))
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)

    def _measure(self, raw: np.ndarray) -> None:
        if self.tap is not None:
            self.tap.feed(raw, self.channels, self.native_sr)
        tracker = self.spatial
        if tracker is None:
            return
        from .spatial import side_of, stereo_split

        tracker.feed(*stereo_split(raw, self.channels),
                     raw.size / self.channels / self.native_sr, side_of(raw, self.channels))

    def _emit(self, pcm: np.ndarray) -> None:
        with self._emit_lock:
            self._filler.mark(time.monotonic())
            resampled = self._res.process(pcm)
            chunks, self._buf = chunk_stream(resampled, self._buf, self.block)
            for chunk in chunks:
                self.on_chunk(chunk)

    def _fill_silence(self) -> None:
        while not self._closing.wait(0.05):
            try:
                with self._emit_lock:
                    self._filler.tick(time.monotonic())
            except Exception as exc:  # noqa: BLE001
                self.error = str(exc)

    def start(self) -> None:
        if self.backend in ("wasapi", "pulse"):
            self._closing.clear()
            if self.backend == "wasapi":
                self._stream.start_stream()
            else:
                self._pulse_thread = threading.Thread(
                    target=self._run_pulse, name="pulse-loopback", daemon=True)
                self._pulse_thread.start()
            self._filler_thread = threading.Thread(
                target=self._fill_silence, name="loopback-silence", daemon=True)
            self._filler_thread.start()
        else:
            self._stream.start()

    def stop(self) -> None:
        self._closing.set()
        if self._filler_thread is not None:
            self._filler_thread.join(timeout=1.0)
            self._filler_thread = None
        if self._pulse_thread is not None:
            self._pulse_thread.join(timeout=4.0)
            self._pulse_thread = None
            return
        try:
            if self.backend == "wasapi":
                self._stream.stop_stream()
                self._stream.close()
            else:
                self._stream.stop()
                self._stream.close()
        except Exception:  # noqa: BLE001
            pass
        finally:
            pa = getattr(self, "_pa", None)
            if pa is not None:
                try:
                    with _PA_LOCK:
                        pa.terminate()
                except Exception:  # noqa: BLE001
                    pass
                self._pa = None

    def __enter__(self) -> LoopbackStream:
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()


class DefaultDeviceWatcher(threading.Thread):
    """盯默认播放设备。变了就回调 —— 回环流在这一刻已经失效，上层必须重建。

    为什么用轮询而不是系统通知：Windows 的 IMMNotificationClient 要注册 COM
    回调接口，在界面的后台线程里做容易和责任线程搞混。两秒一次的字符串比较
    成本可以忽略，而且对"拔耳机"这种动作，两秒的滞后用户感知不到。
    """

    def __init__(self, on_change: Callable[[str, str], None],
                 interval: float = 2.0) -> None:
        super().__init__(name="default-device-watch", daemon=True)
        self.on_change = on_change
        self.interval = max(0.5, float(interval))
        self._stop = threading.Event()
        self._last = _output_key()

    def run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                now = _output_key()
            except Exception:  # noqa: BLE001
                continue
            if now and now != self._last:
                old, self._last = self._last, now
                try:
                    self.on_change(old, now)
                except Exception as exc:  # noqa: BLE001
                    log.info("处理默认设备变化失败：%s", exc)

    def stop(self) -> None:
        self._stop.set()

    def refresh(self) -> None:
        """上层自己重建了流之后调一次，避免同一次变化被重复触发。"""
        try:
            self._last = _output_key()
        except Exception:  # noqa: BLE001
            pass
