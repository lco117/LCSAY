"""扬声器回环采集：PyAudioWPatch / sounddevice 全部换成假的。"""

from __future__ import annotations

import os
import sys
import time
from contextlib import suppress
from types import SimpleNamespace
from typing import ClassVar

import numpy as np
import pytest

from lcsay import audio_loop
from lcsay.audio_loop import DefaultDeviceWatcher, LoopbackStream, LoopDevice


@pytest.fixture(autouse=True)
def no_pulse(monkeypatch):
    """这里测的是 Windows 的两条后端；Linux 的在 test_linux_audio.py。"""
    monkeypatch.setattr(audio_loop, "_on_pulse", lambda: False)


class FakeStream:
    def __init__(self, **kw):
        self.kw = kw
        self.calls: list[str] = []
        self.fail_stop = False

    def start_stream(self):
        self.calls.append("start")

    def stop_stream(self):
        if self.fail_stop:
            raise OSError
        self.calls.append("stop")

    def start(self):
        self.calls.append("start")

    def stop(self):
        self.calls.append("stop")

    def close(self):
        self.calls.append("close")


class FakePa:
    loopbacks: ClassVar[list] = [{"index": 3, "name": "Speakers [Loopback]", "maxInputChannels": 2,
                  "defaultSampleRate": 48000.0}]
    broken = False
    terminate_error = False

    def get_loopback_device_info_generator(self):
        if self.broken:
            raise OSError("enum")
        yield from self.loopbacks

    def get_host_api_info_by_type(self, _kind):
        if self.broken:
            raise OSError("api")
        return {"defaultOutputDevice": 1}

    def get_device_info_by_index(self, _i):
        return {"name": "Speakers"}

    def open(self, **kw):
        return FakeStream(**kw)

    def terminate(self):
        if self.terminate_error:
            raise OSError


@pytest.fixture
def pa(monkeypatch):
    FakePa.broken = FakePa.terminate_error = False
    module = SimpleNamespace(PyAudio=FakePa, paWASAPI=13, paFloat32=1, paContinue=7)
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", module)
    return module


@pytest.fixture
def sd(monkeypatch):
    devices = [
        {"name": "Mic", "max_input_channels": 1, "hostapi": 0, "default_samplerate": 44100.0},
        {"name": "Stereo Mix", "max_input_channels": 2, "hostapi": 0,
         "default_samplerate": 44100.0},
        {"name": "Out", "max_input_channels": 0, "hostapi": 0, "default_samplerate": 44100.0},
    ]
    state = SimpleNamespace(devices=devices, broken=False, hostapi_broken=False)

    def query_devices(kind=None):
        if state.broken:
            raise OSError("no portaudio")
        return {"name": "Out"} if kind else state.devices

    def query_hostapis(_i):
        if state.hostapi_broken:
            raise OSError
        return {"name": "MME"}

    module = SimpleNamespace(query_devices=query_devices, query_hostapis=query_hostapis,
                             InputStream=FakeStream, state=state)
    monkeypatch.setitem(sys.modules, "sounddevice", module)
    return module


def test_enumeration(pa, sd):
    assert [d.index for d in audio_loop.list_loopback_devices()] == [3]
    assert [d.name for d in audio_loop.list_mix_devices()] == ["Stereo Mix"]
    name, devices = audio_loop.scan_devices()
    assert name == "Speakers" and len(devices) == 2
    assert audio_loop.default_output_name() == "Speakers"
    sd.state.hostapi_broken = True
    assert audio_loop.list_mix_devices()[0].hostapi == ""


def test_enumeration_failures(pa, sd, monkeypatch):
    FakePa.broken = FakePa.terminate_error = True
    assert audio_loop.list_loopback_devices() == []
    assert audio_loop.default_output_name() == "Out"
    sd.state.broken = True
    assert audio_loop.list_mix_devices() == []
    assert audio_loop.scan_devices() == ("", [])

    def boom():
        raise OSError

    pa.PyAudio = boom
    assert audio_loop.list_loopback_devices() == []
    assert audio_loop.default_output_name() == ""
    assert audio_loop.scan_devices() == ("", [])
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", None)
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    assert audio_loop.list_loopback_devices() == []
    assert audio_loop.list_mix_devices() == []
    assert audio_loop.default_output_name() == ""


def test_find_device(pa, sd, monkeypatch):
    assert audio_loop.find_device()[1] == "wasapi"
    FakePa.broken = True
    assert audio_loop.find_device()[1] == "mix"
    sd.state.broken = True
    assert audio_loop.find_device() == (None, "")
    with pytest.raises(RuntimeError):
        LoopbackStream(-1, lambda _c: None)


def test_wasapi_stream(pa, sd):
    chunks: list[np.ndarray] = []
    stream = LoopbackStream(3, chunks.append)
    assert stream.backend == "wasapi" and stream.device.index == 3
    with stream:
        frames = np.zeros(48000 // 5 * 2, np.float32).tobytes()
        assert stream._wasapi_callback(frames, 9600, None, 0) == (None, 7)
        assert chunks and chunks[0].size == 1024
        time.sleep(0.45)                       # 让补静音线程跑起来
        stream._wasapi_callback(b"xyz", 1, None, 0)
        assert stream.error
    assert "stop" in stream._stream.calls and stream._pa is None


def test_stop_tolerates_errors(pa, sd):
    stream = LoopbackStream(None, lambda _c: None)
    stream.start()
    stream._stream.fail_stop = True
    FakePa.terminate_error = True
    stream.stop()
    assert stream._filler_thread is None


def test_sounddevice_stream(pa, sd):
    chunks: list[np.ndarray] = []
    stream = LoopbackStream(1, chunks.append)
    assert stream.backend == "mix"
    stream.start()
    stream._sd_callback(np.zeros((8820, 2), np.float32), 8820, None, None)
    assert chunks
    stream._sd_callback(None, 0, None, None)
    stream.stop()
    assert stream._stream.calls == ["start", "stop", "close"]
    device = LoopDevice(index=9, name="x", channels=1, samplerate=16000, is_loopback=False,
                        hostapi="MME")
    assert LoopbackStream(device, chunks.append).backend == "mix"


def test_wasapi_needs_library(sd, monkeypatch):
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", None)
    device = LoopDevice(index=1, name="x", channels=2, samplerate=48000, is_loopback=True,
                        hostapi="Windows WASAPI")
    with pytest.raises(RuntimeError, match="PyAudioWPatch"):
        LoopbackStream(device, lambda _c: None)


@pytest.mark.skipif(os.name != "nt", reason="Core Audio")
def test_default_output_id_real_and_broken(monkeypatch):
    import ctypes

    assert isinstance(audio_loop.default_output_id(), str)

    def boom(*_a, **_k):
        raise OSError

    monkeypatch.setattr(ctypes, "OleDLL", boom)
    assert audio_loop.default_output_id() == ""
    monkeypatch.setattr(audio_loop.os, "name", "posix")
    assert audio_loop.default_output_id() == ""


def test_device_watcher(monkeypatch):
    keys = iter(["a", "a", OSError(), "b", "c"])

    def key():
        item = next(keys, "c")
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(audio_loop, "_output_key", key)
    changes: list = []

    def changed(old, new):
        changes.append((old, new))
        raise RuntimeError("handler failed")

    watcher = DefaultDeviceWatcher(changed)
    watcher.interval = 0.01
    watcher.start()
    deadline = time.time() + 3
    while len(changes) < 2 and time.time() < deadline:
        time.sleep(0.01)
    watcher.stop()
    watcher.join(1)
    assert changes == [("a", "b"), ("b", "c")]
    watcher.refresh()
    with suppress(StopIteration):
        monkeypatch.setattr(audio_loop, "_output_key", lambda: (_ for _ in ()).throw(OSError()))
        watcher.refresh()
