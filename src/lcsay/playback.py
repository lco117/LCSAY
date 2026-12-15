"""回放历史录音：默认（或选定的）播放设备，一次一段。

扬声器通道录的正是默认播放设备，所以回放期间（外加一点尾巴）引擎会把那一路
静音，否则回放的声音会被当成别人又说了一遍。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import numpy as np

log = logging.getLogger("playback")

RATE = 16000
TAIL_S = 0.4            # 声卡缓冲里还没放完的那一截
MONITOR_BACKLOG_S = 0.25


class Player:
    def __init__(self, opener=None) -> None:
        self._opener = opener
        self._lock = threading.Lock()
        self._stream: Any = None
        self._pcm = np.zeros(0, dtype=np.float32)
        self._pos = 0
        self._done = True
        self._quiet_after = 0.0
        self._paused = False
        self._monitor: Any = None
        self.monitor_rms = 0.0              # 试听时麦克风的音量，给界面画反馈条
        #: 播放设备名（空 = 系统默认）与音量 0~1
        self.device = ""
        self.volume = 1.0

    @property
    def playing(self) -> bool:
        """有一段正在放（暂停着也算）。"""
        return self._stream is not None and not self._done

    @property
    def paused(self) -> bool:
        return self.playing and self._paused

    @property
    def suppressing(self) -> bool:
        """这会儿扬声器通道听到的是不是我们自己放的声音。"""
        return ((self.playing and not self._paused) or self._monitor is not None
                or time.monotonic() < self._quiet_after)

    @property
    def position(self) -> float:
        return self._pos / RATE

    @property
    def duration(self) -> float:
        return len(self._pcm) / RATE

    def seek(self, seconds: float) -> bool:
        """跳到这一段的第 `seconds` 秒接着放（暂停着就停在那儿）。没在放返回 False。"""
        with self._lock:
            if self._stream is None or self._done or not len(self._pcm):
                return False
            self._pos = max(0, min(len(self._pcm) - 1, int(seconds * RATE)))
            self._quiet_after = time.monotonic() + TAIL_S
        return True

    # ---------- 麦克风试听 ----------
    @property
    def monitoring(self) -> bool:
        return self._monitor is not None

    def start_monitor(self, device: int | None, mic_factory=None) -> bool:
        """把麦克风直接放到播放设备上，听听自己是什么声音。打不开返回 False。"""
        self.stop()
        self.stop_monitor()
        lock = threading.Lock()
        waiting = [np.zeros(0, dtype=np.float32)]
        keep = int(RATE * MONITOR_BACKLOG_S)

        def push(chunk: np.ndarray) -> None:
            if len(chunk):
                self.monitor_rms = float(np.sqrt(np.mean(np.square(chunk))))
            with lock:                          # 两块声卡时钟不一样：攒多了丢旧的
                waiting[0] = np.concatenate([waiting[0], chunk])[-keep:]

        def fill(out, frames, _time=None, _status=None) -> None:
            with lock:
                chunk, waiting[0] = waiting[0][:frames], waiting[0][frames:]
            out[:] = 0
            out[:len(chunk), 0] = chunk * self.volume

        opened: list[Any] = []
        try:
            if mic_factory is None:
                from .audio import MicStream

                mic_factory = MicStream
            opened.append(mic_factory(device, push, blocksize_16k=320))
            opened.append(self._open(fill))
            for stream in opened:
                stream.start()
        except Exception as exc:  # noqa: BLE001
            log.warning("麦克风试听打不开：%s", exc)
            for stream in opened:
                _shut(stream)
            return False
        self._monitor = opened
        return True

    def stop_monitor(self) -> None:
        streams, self._monitor = self._monitor, None
        self.monitor_rms = 0.0
        if streams is None:
            return
        for stream in streams:
            _shut(stream)
        self._quiet_after = time.monotonic() + TAIL_S

    def _open(self, callback):
        if self._opener is not None:
            return self._opener(callback)
        import sounddevice

        return sounddevice.OutputStream(samplerate=RATE, channels=1, dtype="float32",
                                        device=output_index(self.device), callback=callback)

    def _fill(self, out, frames, _time=None, _status=None) -> None:
        out[:] = 0
        if self._paused:
            return
        chunk = self._pcm[self._pos:self._pos + frames]
        out[:len(chunk), 0] = chunk * self.volume
        self._pos += len(chunk)
        self._quiet_after = time.monotonic() + TAIL_S
        if self._pos >= len(self._pcm):
            self._done = True

    def play(self, pcm: np.ndarray) -> bool:
        """放一段（打断正在放的）。打不开播放设备返回 False。"""
        self.stop_monitor()
        self.stop()
        with self._lock:
            self._pcm = np.asarray(pcm, dtype=np.float32).reshape(-1)
            self._pos = 0
            self._paused = False
            self._done = not len(self._pcm)
            self._quiet_after = time.monotonic() + TAIL_S
            try:
                self._stream = self._open(self._fill)
                self._stream.start()
            except Exception as exc:  # noqa: BLE001
                log.warning("打开播放设备失败：%s", exc)
                self._stream, self._done = None, True
                return False
        return True

    def pause(self) -> None:
        if self.playing and not self._paused:
            self._paused = True
            self._quiet_after = time.monotonic() + TAIL_S

    def resume(self) -> None:
        self._paused = False

    def set_device(self, name: str) -> bool:
        """换播放设备；正在放的从原位置接着放。"""
        if name == self.device:
            return True
        self.device = name
        with self._lock:
            old = self._stream
            if old is None or self._done:
                return True
            _close(old, "abort")
            try:
                self._stream = self._open(self._fill)
                self._stream.start()
            except Exception as exc:  # noqa: BLE001
                log.warning("打开播放设备失败：%s", exc)
                self._stream, self._done = None, True
                return False
        return True

    def stop(self) -> None:
        with self._lock:
            stream, self._stream = self._stream, None
            self._done = True
        if stream is None:
            return
        # 放完了的流让缓冲里剩下的走完；中途打断的立刻停
        _close(stream, "abort" if self._pos < len(self._pcm) else "stop")


def _shut(stream: Any) -> None:
    """麦克风流只有 stop()（自带 close），播放流还要单独 close。"""
    for name in ("stop", "close"):
        method = getattr(stream, name, None)
        if method is not None:
            try:
                method()
            except Exception as exc:  # noqa: BLE001
                log.debug("关闭试听流失败：%s", exc)


def _close(stream: Any, how: str) -> None:
    for name in (how, "close"):
        try:
            getattr(stream, name)()
        except Exception as exc:  # noqa: BLE001
            log.debug("关闭播放流失败：%s", exc)


def output_index(name: str) -> int | None:
    """按名字找播放设备；没指定或找不到就用系统默认。"""
    if not name:
        return None
    from .audio import list_output_devices

    found = next((d for d in list_output_devices() if d["name"] == name), None)
    if found is None:
        log.warning("找不到播放设备「%s」，改用系统默认", name)
        return None
    return int(found["index"])
