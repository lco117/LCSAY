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
