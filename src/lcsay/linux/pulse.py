"""录正在播放的声音：整个输出设备，或者只录某一个程序。

用系统自带的 `pactl` / `parec`，PulseAudio 和 PipeWire（pipewire-pulse）都认，不用另编译什么。
录出来统一是 48 kHz 交错双声道 float32，和 Windows 那边一样。
"""

from __future__ import annotations

import json
import logging
import os
import select
import shutil
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

import numpy as np

log = logging.getLogger("linux.pulse")

RATE = 48000
CHANNELS = 2
FRAME_BYTES = CHANNELS * 4
TOOLS = ("pactl", "parec")
#: 几路声音混在一起时一块多少帧（32 毫秒）
MIX_FRAMES = 1536
#: 声音列表至少隔这么久才重查一遍：拖音量条会连着来一串通知
SYNC_S = 0.2
#: 一路录音刚断，隔这么久才再试
RETRY_S = 2.0
ALIVE_S = 1.0

OnPacket = Callable[[np.ndarray], None]


@dataclass(frozen=True)
class Sink:
    name: str                       # 系统里的名字，重启后不变
    label: str                      # 给人看的名字
    monitor: str                    # 录它的声音要打开的那个源


@dataclass(frozen=True)
class AppStream:
    """某个程序正开着的一路声音。"""

    index: int
    app: str
    title: str
    pid: int


def available() -> bool:
    return all(shutil.which(tool) for tool in TOOLS)


def _env() -> dict[str, str]:
    # 系统语言是德语之类时，旧版 pactl 会把小数点写成逗号，JSON 就读不了
    return {**os.environ, "LC_ALL": "C.UTF-8"}


def _query(*args: str) -> Any:
    done = subprocess.run(["pactl", "-f", "json", *args], capture_output=True, timeout=8,
                          env=_env(), check=False)
    if done.returncode:
        raise OSError(done.stderr.decode("utf-8", "replace").strip() or "pactl")
    return json.loads(done.stdout.decode("utf-8", "replace"))


# ---------------------------------------------------------------- 设备

def parse_sinks(data: Any, default: str) -> list[Sink]:
    """默认的那个排第一：两个同名设备时按名字找也先找到它。"""
    sinks = [Sink(str(item["name"]), str(item.get("description") or item["name"]),
                  str(item.get("monitor_source") or f"{item['name']}.monitor"))
             for item in data if item.get("name")]
    return sorted(sinks, key=lambda sink: sink.name != default)


def default_sink() -> str:
    """默认播放设备在系统里的名字。拿不到返回空串。"""
    try:
        return str(_query("info").get("default_sink_name") or "")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log.info("读不到默认播放设备：%s", exc)
        return ""


def sinks() -> tuple[str, list[Sink]]:
    """(默认设备给人看的名字, 全部播放设备)。"""
    default = default_sink()
    try:
        found = parse_sinks(_query("list", "sinks"), default)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log.info("列不出播放设备：%s", exc)
        return "", []
    label = found[0].label if found and found[0].name == default else ""
    return label, found


# ---------------------------------------------------------------- 程序

def parse_streams(data: Any) -> list[AppStream]:
    found = []
    for item in data:
        props = item.get("properties") or {}
        name = str(props.get("application.name") or "").strip()
        binary = str(props.get("application.process.binary") or "").strip()
        # Wine / Proton 里的程序，文件名都是 wine64-preloader，真名在程序名里
        app = name if name.lower().endswith(".exe") else (binary or name)
        if not app or "index" not in item:
            continue
        pid = str(props.get("application.process.id") or "")
        found.append(AppStream(int(item["index"]), app, "" if name == app else name,
                               int(pid) if pid.isdigit() else 0))
    return found


def streams() -> list[AppStream]:
    """现在开着的每一路声音，不含自己的。"""
    mine = os.getpid()
    return [stream for stream in parse_streams(_query("list", "sink-inputs"))
            if stream.pid != mine]


# ---------------------------------------------------------------- 录

class _Recorder:
    """一个 `parec` 进程。"""

    def __init__(self, target: str) -> None:
        self._process = subprocess.Popen(
            ["parec", "--raw", "--format=float32le", f"--rate={RATE}", f"--channels={CHANNELS}",
             "--latency-msec=20", "--client-name=LCSAY", target],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=_env())
        assert self._process.stdout is not None
        self.fd = self._process.stdout.fileno()
        self._rest = b""

    def read(self) -> np.ndarray | None:
        """有数据时调。录音断了返回 None。"""
        data = os.read(self.fd, 1 << 16)
        if not data:
            return None
        data = self._rest + data
        whole = len(data) - len(data) % FRAME_BYTES
        self._rest = data[whole:]
        return np.frombuffer(data[:whole], dtype=np.float32)

    def close(self) -> str:
        """收掉，返回它报的错。"""
        self._process.terminate()
        try:
            _out, err = self._process.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            self._process.kill()
            _out, err = self._process.communicate()
        return err.decode("utf-8", "replace").strip()


def record(source: str, on_packet: OnPacket, stop: Any) -> None:
    """阻塞着录一个源，直到 `stop` 置位；中途断了就抛 OSError。"""
    recorder = _Recorder(f"--device={source}")
    broken = False
    try:
        while not stop.is_set():
            if not select.select([recorder.fd], [], [], 0.1)[0]:
                continue
            raw = recorder.read()
            if raw is None:
                broken = True
                break
            if raw.size:
                on_packet(raw)
    finally:
        message = recorder.close()
    if broken:
        raise OSError(message or f"parec {source}")


class _Blocks:
    """把一路长短不一的数据切成 `MIX_FRAMES` 帧一块，交给混音。"""

    def __init__(self, push: OnPacket) -> None:
        self._push = push
        self._rest = np.zeros(0, dtype=np.float32)

    def feed(self, raw: np.ndarray) -> None:
        data = np.concatenate([self._rest, raw])
        size = MIX_FRAMES * CHANNELS
        whole = data.size - data.size % size
        for start in range(0, whole, size):
            self._push(data[start:start + size])
        self._rest = data[whole:].copy()


class _AppRecorder:
    """录一个程序的全部声音。它可能同时开着几路（浏览器每个标签页一路），随时增减。"""

    def __init__(self, app: str, on_packet: OnPacket) -> None:
        self._app, self._on_packet = app.lower(), on_packet
        self._tracks: dict[int, _Recorder] = {}
        self._feeds: dict[int, OnPacket] = {}
        self._retry: dict[int, float] = {}

    @property
    def fds(self) -> dict[int, int]:
        return {track.fd: index for index, track in self._tracks.items()}

    def sync(self, now: float) -> None:
        """按系统里现在有哪几路，补开新的、收掉没了的。"""
        wanted = {stream.index for stream in streams() if stream.app.lower() == self._app}
        gone = [index for index in self._tracks if index not in wanted]
        fresh = [index for index in wanted
                 if index not in self._tracks and now >= self._retry.get(index, 0.0)]
        for index in gone:
            self._tracks.pop(index).close()
        for index in fresh:
            self._tracks[index] = _Recorder(f"--monitor-stream={index}")
        self._retry = {index: at for index, at in self._retry.items() if index in wanted}
        if gone or fresh:
            self._rewire()

    def _rewire(self) -> None:
        from ..audio_process import ChunkMixer

        if len(self._tracks) == 1:
            self._feeds = dict.fromkeys(self._tracks, self._on_packet)
            return
        mixer = ChunkMixer(len(self._tracks), self._on_packet)
        self._feeds = {
            index: _Blocks(lambda block, slot=slot: mixer.push(slot, block)).feed  # type: ignore[misc]
            for slot, index in enumerate(self._tracks)}

    def read(self, index: int, now: float) -> None:
        raw = self._tracks[index].read()
        if raw is None:                         # 这一路关了，或者没录上
            message = self._tracks.pop(index).close()
            self._retry[index] = now + RETRY_S
            if message:
                log.info("录 %s 的一路声音断了：%s", self._app, message)
            self._rewire()
        elif raw.size:
            self._feeds[index](raw)

    @property
    def retry_due(self) -> float:
        return min(self._retry.values(), default=float("inf"))

    def close(self) -> None:
        for track in self._tracks.values():
            track.close()
        self._tracks.clear()


def capture(app: str, on_packet: OnPacket, stop: Any, alive: Callable[[], bool]) -> None:
    """阻塞采集一个程序的声音，契约同 `audio_process.capture`。它没在出声时就等着。"""
    events = subprocess.Popen(["pactl", "subscribe"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_env())
    assert events.stdout is not None
    event_fd = events.stdout.fileno()
    recorder = _AppRecorder(app, on_packet)
    changed, synced, checked = True, float("-inf"), time.monotonic()
    try:
        while not stop.is_set():
            now = time.monotonic()
            if (changed or now >= recorder.retry_due) and now - synced >= SYNC_S:
                changed, synced = False, now
                recorder.sync(now)
            fds = recorder.fds
            for fd in select.select([event_fd, *fds], [], [], 0.1)[0]:
                if fd == event_fd:
                    data = os.read(event_fd, 1 << 16)
                    if not data:
                        raise OSError("和声音服务的连接断了")
                    changed = changed or b"sink-input" in data
                else:
                    recorder.read(fds[fd], now)
            if now - checked > ALIVE_S:
                checked = now
                if not alive():
                    break
    finally:
        recorder.close()
        events.terminate()
        with suppress(subprocess.TimeoutExpired):
            events.wait(timeout=2)
        events.stdout.close()
