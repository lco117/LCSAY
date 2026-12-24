"""把指定软件的声音复制一份送进 VB-CABLE 的播放端（VRChat 把 CABLE Output 当麦克风就能听到）。

采集用按进程回环（`audio_process.capture`），所以软件本来的输出不受影响：它还是照常从
耳机里响，等于「同时走耳机和 CABLE」。想让某个软件只走 CABLE，要在 Windows 的音量合成器里
把它的输出设备改成 CABLE，这件事系统没有开放给第三方程序做。

记住的是程序名（如 `cloudmusic.exe`）：没开就等着，开了自动接上。
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable

import numpy as np

from . import audio_process, tts_route
from .audio_loop import downmix

log = logging.getLogger("app_relay")

RATE = audio_process.RATE
MAX_BUFFER_S = 0.4            # 缓冲最多攒这么久，再多就丢最老的：宁可掉一小段也别越拖越晚
BLOCK = 480                   # 10 ms


class _Feed:
    """一个软件的待播缓冲：采集线程放进来，播放回调取走。"""

    def __init__(self) -> None:
        self._chunks: deque[np.ndarray] = deque()
        self._frames = 0
        self._lock = threading.Lock()

    def put(self, pcm: np.ndarray) -> None:
        with self._lock:
            self._chunks.append(pcm)
            self._frames += len(pcm)
            limit = int(MAX_BUFFER_S * RATE)
            while self._frames > limit and len(self._chunks) > 1:
                self._frames -= len(self._chunks.popleft())

    def take(self, frames: int) -> np.ndarray:
        out = np.zeros(frames, dtype=np.float32)
        have = 0
        with self._lock:
            while have < frames and self._chunks:
                head = self._chunks[0]
                n = min(frames - have, len(head))
                out[have:have + n] = head[:n]
                have += n
                if n == len(head):
                    self._chunks.popleft()
                else:
                    self._chunks[0] = head[n:]
                self._frames -= n
        return out


def mix(feeds: list[_Feed], frames: int, gain: float) -> np.ndarray:
    """各软件的声音相加；超出范围的截到 ±1，免得破音。"""
    total = np.zeros(frames, dtype=np.float32)
    for feed in feeds:
        total += feed.take(frames)
    return np.clip(total * gain, -1.0, 1.0)


def _open_cable(callback: Callable, device_name: str):
    import sounddevice as sd

    outputs = tts_route.wasapi_devices("output")
    name = device_name or tts_route.default_cable(outputs)
    found = next((d for d in outputs if d["name"] == name), None)
    if found is None:
        raise OSError("没找到 VB-CABLE 的播放端（CABLE Input），先装好 VB-CABLE")
    return sd.OutputStream(samplerate=RATE, channels=2, dtype="float32", blocksize=BLOCK,
                           device=found["index"], callback=callback,
                           extra_settings=sd.WasapiSettings(auto_convert=True))


class AppRelay:
    """`settings_provider()` 给出 relay_apps（程序名列表）、relay_gain（百分数）、relay_output。
    `apply()` 在设置变了时调用：该开的开、该关的关。"""

    def __init__(self, settings_provider: Callable,
                 capturer: Callable[..., None] = audio_process.capture,
                 finder: Callable[[str], int | None] = audio_process.find_pid,
                 opener: Callable = _open_cable) -> None:
        self._settings = settings_provider
        self._capturer, self._finder, self._opener = capturer, finder, opener
        self._feeds: dict[str, _Feed] = {}
        self._stops: dict[str, threading.Event] = {}
        self._stream = None
        self._lock = threading.Lock()
        self._closed = False
        self.error = ""

    def wanted(self) -> list[str]:
        s = self._settings()
        apps = getattr(s, "relay_apps", [])
        out: list[str] = []
        for exe in apps if isinstance(apps, list) else []:
            exe = str(exe).strip()
            if exe and exe.lower() not in {x.lower() for x in out}:
                out.append(exe)
        return out

    def start(self) -> None:
        """程序启动时用：在后台接上。初始化声卡、打开 CABLE 要一两秒，不能占着界面线程。"""
        if self.wanted():
            threading.Thread(target=self.apply, name="relay-start", daemon=True).start()

    def apply(self) -> None:
        with self._lock:
            if self._closed:                    # 后台还没接上就退出了：别再打开
                return
            wanted = self.wanted()              # 拿到锁再读：等锁时设置可能又变了
            for exe in [e for e in self._stops if e not in wanted]:
                self._stops.pop(exe).set()
                self._feeds.pop(exe, None)
            if wanted and self._stream is None and audio_process.supported():
                try:
                    self._stream = self._opener(self._fill, str(
                        getattr(self._settings(), "relay_output", "") or ""))
                    self._stream.start()
                    self.error = ""
                except Exception as exc:  # noqa: BLE001
                    self.error = str(exc)
                    log.warning("打开 CABLE 失败：%s", exc)
                    self._stream = None
                    return
            for exe in wanted:
                if exe not in self._stops:
                    stop = threading.Event()
                    self._stops[exe], self._feeds[exe] = stop, _Feed()
                    threading.Thread(target=self._follow, args=(exe, stop), daemon=True,
                                     name=f"relay-{exe}").start()
            if not wanted and self._stream is not None:
                self._close_stream()

    def _close_stream(self) -> None:
        stream, self._stream = self._stream, None
        for name in ("stop", "close"):
            try:
                getattr(stream, name)()
            except Exception as exc:  # noqa: BLE001
                log.debug("关闭转发流失败：%s", exc)

    def _fill(self, out, frames, _time=None, _status=None) -> None:
        gain = float(getattr(self._settings(), "relay_gain", 100) or 0) / 100.0
        mono = mix(list(self._feeds.values()), frames, gain)
        out[:, 0] = mono
        out[:, 1] = mono

    def _follow(self, exe: str, stop: threading.Event) -> None:
        """软件没开就每秒找一次；开了就采它的声音，退出后接着等。"""
        while not stop.is_set():
            try:
                pid = self._finder(exe)
                feed = self._feeds.get(exe)
                if pid is not None and feed is not None:
                    log.info("开始把 %s 的声音送进 CABLE（进程 %d）", exe, pid)
                    self._capturer(     # 采来的是交错双声道，缓冲按单声道一帧一个数算
                        pid, lambda raw, f=feed: f.put(downmix(raw, audio_process.CHANNELS)),
                        stop, lambda p=pid: self._finder(exe) == p)
            except Exception as exc:  # noqa: BLE001
                self.error = str(exc)
                log.warning("转发 %s 失败：%s", exe, exc)
            stop.wait(1.0)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for stop in self._stops.values():
                stop.set()
            self._stops.clear()
            self._feeds.clear()
            self._close_stream()
