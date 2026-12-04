"""回放历史录音：默认播放设备，一次一段。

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

    @property
    def playing(self) -> bool:
        return self._stream is not None and not self._done

    @property
    def suppressing(self) -> bool:
        """这会儿扬声器通道听到的是不是我们自己放的声音。"""
        return self.playing or time.monotonic() < self._quiet_after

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
                                        callback=callback)

    def _fill(self, out, frames, _time=None, _status=None) -> None:
        chunk = self._pcm[self._pos:self._pos + frames]
        out[:] = 0
        out[:len(chunk), 0] = chunk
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

    def stop(self) -> None:
        with self._lock:
            stream, self._stream = self._stream, None
            self._done = True
        if stream is None:
            return
        # 放完了的流让缓冲里剩下的走完；中途打断的立刻停
        for name in ("abort" if self._pos < len(self._pcm) else "stop", "close"):
            try:
                getattr(stream, name)()
            except Exception as exc:  # noqa: BLE001
                log.debug("关闭播放流失败：%s", exc)
