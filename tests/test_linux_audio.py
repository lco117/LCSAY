"""Linux 上录正在播放的声音。解析部分哪都能跑；真录的要有声音服务，CI 里单独起一个。"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from contextlib import suppress

import numpy as np
import pytest

from lcsay.linux import pulse


def test_default_device_comes_first():
    data = [{"name": "hdmi", "description": "HDMI", "monitor_source": "hdmi.monitor"},
            {"name": "usb", "description": "耳机"}]
    assert pulse.parse_sinks(data, "usb") == [pulse.Sink("usb", "耳机", "usb.monitor"),
                                              pulse.Sink("hdmi", "HDMI", "hdmi.monitor")]


def test_programs_get_the_name_people_know():
    def item(index, name, binary, pid="7"):
        return {"index": index, "properties": {
            "application.name": name, "application.process.binary": binary,
            "application.process.id": pid}}

    found = pulse.parse_streams([
        item(1, "VRChat.exe", "wine64-preloader"), item(2, "Google Chrome", "chrome"),
        item(3, "mpv", "", ""), {"index": 4}])
    assert found == [pulse.AppStream(1, "VRChat.exe", "", 7),
                     pulse.AppStream(2, "chrome", "Google Chrome", 7),
                     pulse.AppStream(3, "mpv", "", 0)]


def test_mixed_blocks_keep_every_sample():
    got: list[np.ndarray] = []
    blocks = pulse._Blocks(got.append)
    data = np.arange(pulse.MIX_FRAMES * pulse.CHANNELS * 3, dtype=np.float32)
    for part in np.split(data, [100, 5000, 5002]):
        blocks.feed(part)
    assert [block.size for block in got] == [pulse.MIX_FRAMES * pulse.CHANNELS] * 3
    assert np.array_equal(np.concatenate(got), data)


# ---------------------------------------------------------------- 真录

def _server() -> bool:
    if sys.platform != "linux" or not pulse.available():
        return False
    try:
        return subprocess.run(["pactl", "info"], capture_output=True, timeout=8,
                              check=False).returncode == 0
    except subprocess.TimeoutExpired:
        return False


needs_server = pytest.mark.skipif(not _server(), reason="没有在运行的声音服务")


@pytest.fixture
def sink():
    """一个只存在于测试里的播放设备：不出声，也不碰麦克风。"""
    name = "lcsay_test"
    module = subprocess.run(["pactl", "load-module", "module-null-sink", f"sink_name={name}"],
                            capture_output=True, text=True, timeout=20, check=True).stdout.strip()
    yield name
    subprocess.run(["pactl", "unload-module", module], timeout=20, check=False)


@pytest.fixture
def play(sink):
    """用某个程序名放一个音高的正弦波，测完全部停掉。"""
    players = []

    def start(app: str, hz: float) -> subprocess.Popen:
        t = np.arange(pulse.RATE * 20) / pulse.RATE
        tone = np.repeat((np.sin(2 * np.pi * hz * t) * 0.2).astype(np.float32), 2).tobytes()
        player = subprocess.Popen(
            ["pacat", "--raw", "--format=float32le", f"--rate={pulse.RATE}", "--channels=2",
             "--latency-msec=50", f"--client-name={app}", f"--device={sink}"],
            stdin=subprocess.PIPE)

        def feed() -> None:
            with suppress(OSError, ValueError):
                player.stdin.write(tone)

        threading.Thread(target=feed, daemon=True).start()
        players.append(player)
        return player

    yield start
    for player in players:
        player.kill()
        player.wait(timeout=5)


def _wait(check, seconds: float = 15.0) -> None:
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "等太久"
        time.sleep(0.05)


def _level(audio: np.ndarray, hz: float, rate: int) -> float:
    """这个音高有多响（约等于正弦波的幅度）。"""
    t = np.arange(audio.size) / rate
    return float(2 * abs(np.mean(audio * np.exp(-2j * np.pi * hz * t))))


@needs_server
def test_hears_a_whole_device(sink, play):
    from lcsay.audio_loop import LoopbackStream, scan_devices

    device = next(d for d in scan_devices()[1] if d.source == f"{sink}.monitor")
    chunks: list[np.ndarray] = []
    stream = LoopbackStream(device, chunks.append)
    play("anything", 440.0)
    stream.start()
    try:
        _wait(lambda: sum(np.abs(c).max() > 0.1 for c in list(chunks)) > 20)
    finally:
        stream.stop()
    assert stream.backend == "pulse" and not stream.error
    assert {c.shape for c in chunks} == {(1024,)}
    assert _level(np.concatenate(chunks[-12:-2]), 440.0, 16000) > 0.15


@needs_server
def test_hears_only_the_chosen_program(play):
    """选中的程序先开一路、再加一路，都听得到；同一设备上别的程序听不到。"""
    from lcsay.audio_process import ProcessStream, find_pid, list_window_apps

    play("Other.exe", 1000.0)
    chunks: list[np.ndarray] = []
    stream = ProcessStream("vrchat.exe", chunks.append)
    stream.start()
    try:
        time.sleep(1.0)
        assert not chunks                                   # 程序还没开
        play("VRChat.exe", 440.0)

        def heard(hz: float) -> bool:
            recent = list(chunks)[-10:]
            return len(recent) == 10 and _level(np.concatenate(recent), hz, 16000) > 0.15

        _wait(lambda: heard(440.0))
        assert "VRChat.exe" in dict(list_window_apps()) and find_pid("VRChat.exe") is not None
        play("VRChat.exe", 700.0)
        _wait(lambda: heard(700.0) and heard(440.0))
        assert _level(np.concatenate(chunks[-10:]), 1000.0, 16000) < 0.01
    finally:
        began = time.monotonic()
        stream.stop()
    assert time.monotonic() - began < 3.0 and not stream.error
