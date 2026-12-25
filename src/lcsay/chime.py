"""气泡发出去时的提示音：软件自己放，VRChat 的气泡本来就没有声音。

默认是软件合成的一声很短的「啵」，不带任何音频文件；用户也可以导入自己的音频。
放给自己听（走「发送与悬浮条」页选的播放设备），可选同时送进 VB-CABLE 让别人也听到。
设备怎么打开、解码、同时放几路，都沿用音效板那一套。
"""

from __future__ import annotations

import logging
import shutil
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from . import soundpad

log = logging.getLogger("chime")

RATE = soundpad.RATE
PREFIX = "chime-"                 # 导入的提示音放在 sounds/ 里，文件名都以它开头
GAP_S = 0.12                       # 两声之间至少隔这么久，连发时不糊成一团
POP_S = 0.11


def synth_pop() -> np.ndarray:
    """一声很短的「啵」：音高很快从 640 Hz 滑到 280 Hz，指数衰减。(n, 2) float32。"""
    t = np.arange(int(RATE * POP_S)) / RATE
    phase = 2 * np.pi * (280 * t + (640 - 280) / 38.0 * (1 - np.exp(-38.0 * t)))
    attack = np.minimum(1.0, t / 0.002)
    body = np.sin(phase) * np.exp(-t * 38.0) * attack
    body += 0.18 * np.sin(2 * phase) * np.exp(-t * 70.0) * attack
    body *= 0.8 / max(1e-6, float(np.abs(body).max()))
    return np.repeat(body.astype(np.float32)[:, None], 2, axis=1)


def unlimited_decode(path: Path) -> Any:
    """提示音不限长短（音效板那边限 5 分钟）。"""
    return soundpad.decode(path, max_seconds=None)


def import_file(source: str | Path) -> str:
    """把用户选的音频复制进数据目录，返回存下的文件名。放不了的抛 ValueError。"""
    src = Path(source)
    if src.suffix.lower() not in soundpad.EXTENSIONS:
        raise ValueError("只支持 wav / mp3 / flac / ogg")
    try:
        pcm = unlimited_decode(src)
    except Exception as exc:
        raise ValueError(f"打不开这个音频：{exc}") from exc
    if not len(pcm):
        raise ValueError("这个音频是空的")
    folder = soundpad.sounds_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stem = "".join(c for c in src.stem if c not in '\\/:*?"<>|').strip()[:40]
    stem = stem or uuid.uuid4().hex[:8]
    name = f"{PREFIX}{stem}{src.suffix.lower()}"
    count = 2
    while (folder / name).exists():                  # 同名的不覆盖：换个文件，下拉里并排放着
        name = f"{PREFIX}{stem}-{count}{src.suffix.lower()}"
        count += 1
    shutil.copyfile(src, folder / name)
    return name


def imported() -> list[str]:
    """已经导入的提示音文件名（下拉里列出来）。"""
    folder = soundpad.sounds_dir()
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir()
                  if p.is_file() and p.name.startswith(PREFIX)
                  and p.suffix.lower() in soundpad.EXTENSIONS)


def label_of(name: str) -> str:
    """文件名 → 下拉里显示的名字。"""
    return Path(name).stem.removeprefix(PREFIX)


class Chime:
    def __init__(self, settings: Callable[[], Any], opener: Callable[..., Any] | None = None,
                 decoder: Callable[[Path], Any] | None = None) -> None:
        self._settings = settings
        self._opener = opener or soundpad.SoundPad._open_device
        self._decoder = decoder or unlimited_decode
        self._lock = threading.Lock()
        self._voices: list[soundpad._Voice] = []
        self._last = 0.0
        self._cache: tuple[str, Any] | None = None
        self.last_error = ""

    def sound(self) -> tuple[str, float]:
        """(导入的文件名，空 = 内置的；音量)。"""
        s = self._settings()
        return str(getattr(s, "send_sound_file", "") or ""), float(
            getattr(s, "send_sound_volume", 0.5))

    def builtin(self) -> np.ndarray:
        return synth_pop()

    def _pcm(self, file: str) -> Any:
        with self._lock:
            if self._cache is not None and self._cache[0] == file:
                return self._cache[1]
        try:
            pcm = self._decoder(soundpad.sounds_dir() / file) if file else self.builtin()
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            log.info("提示音文件打不开，改用内置的：%s", exc)
            file, pcm = "", self.builtin()
        with self._lock:
            self._cache = (file, pcm)
        return pcm

    def targets(self) -> list[str]:
        """放到哪些设备：自己听的那个；开了「送进 CABLE」再加一路虚拟声卡。"""
        s = self._settings()
        listen = str(getattr(s, "playback_device", "") or "") or soundpad.SYSTEM_DEFAULT
        out = [listen]
        if getattr(s, "send_sound_cable", False):
            try:
                from . import tts_route

                cable = tts_route.default_cable(tts_route.wasapi_devices("output"))
            except Exception:  # noqa: BLE001
                cable = None
            if cable and cable != listen:
                out.append(cable)
        return out

    def play(self) -> None:
        """放一声（后台线程，不卡发送）。"""
        import time

        now = time.monotonic()
        if now - self._last < GAP_S:
            return
        self._last = now
        threading.Thread(target=self._play, name="chime", daemon=True).start()

    def _play(self) -> None:
        file, loud = self.sound()
        if loud <= 0:                       # 音量图标点成了静音
            return
        volume = max(0.05, min(1.0, loud))
        pcm = self._pcm(file)
        opened = []
        for device in self.targets():
            try:
                voice = soundpad._Voice(pcm, volume, lambda cb, d=device: self._opener(d, cb))
                voice.start()
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{device}：{exc}"
                log.info("提示音播放失败：%s", self.last_error)
                continue
            opened.append(voice)
        with self._lock:
            old, self._voices = self._voices, []
            self._voices = [v for v in old if not v.done] + opened
        for voice in old:
            if voice.done:
                voice.close()               # 放完的流收掉，别越攒越多

    def close(self) -> None:
        with self._lock:
            voices, self._voices = self._voices, []
        for voice in voices:
            voice.close()
