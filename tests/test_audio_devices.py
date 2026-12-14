"""麦克风采集、重采样、环形缓冲、按程序采集、全局热键：系统接口全部换成假的。"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from lcsay import audio, audio_process, hotkey
from lcsay.audio import AudioRing, MicStream, StreamResampler, resample
from lcsay.hotkey import HotkeyError


class Stream:
    fail_stop = False

    def __init__(self, **kw):
        self.kw = kw
        self.calls: list[str] = []

    def start(self):
        self.calls.append("start")

    def stop(self):
        self.calls.append("stop")

    def close(self):
        self.calls.append("close")


@pytest.fixture
def sd(monkeypatch):
    state = SimpleNamespace(bad_rates=set(), broken=False, devices=[
        {"name": "Mic", "max_input_channels": 1, "max_output_channels": 0, "hostapi": 0,
         "default_samplerate": 44100.0},
        {"name": "Out", "max_input_channels": 0, "max_output_channels": 2, "hostapi": 9,
         "default_samplerate": 48000.0},
    ])

    def query_devices(device=None, kind=None):
        if state.broken:
            raise OSError("gone")
        if device is not None:
            return state.devices[0]
        return state.devices

    def query_hostapis(index):
        if index == 9:
            raise OSError
        return {"name": "MME"}

    def check(samplerate, **_kw):
        if samplerate in state.bad_rates:
            raise ValueError

    module = SimpleNamespace(
        query_devices=query_devices, query_hostapis=query_hostapis,
        check_input_settings=check, InputStream=Stream,
        default=SimpleNamespace(device=(0, 1)),
        rec=lambda frames, **_kw: np.zeros((frames, 1), np.float32), wait=lambda: None)
    monkeypatch.setitem(sys.modules, "sounddevice", module)
    return state


def test_device_lists(sd):
    assert [d["name"] for d in audio.list_devices()] == ["Mic"]
    assert [d["name"] for d in audio.list_output_devices()] == ["Out"]
    assert audio._hostapi_name(9) == ""
    sd.broken = True
    assert audio.list_devices() == [] and audio.list_output_devices() == []


def test_sample_rates(sd):
    assert audio.device_samplerate(0) == 44100.0
    assert audio.find_working_samplerate(0) == 16000
    sd.bad_rates = {16000, 48000}
    assert audio.find_working_samplerate(0) == 44100
    assert audio.find_working_samplerate(0, [16000]) == 44100
    sd.broken = True
    assert audio.device_samplerate(0) == 48000.0


def test_mic_stream_and_record(sd):
    sd.bad_rates = {16000}
    chunks: list[np.ndarray] = []
    with MicStream(0, chunks.append) as mic:
        mic._callback(np.zeros((mic.block_native, 1), np.float32), 0, None, None)
    assert mic.native_sr == 48000 and chunks and chunks[0].size < mic.block_native
    pcm, rate, seconds = audio.record(0, 0.1)
    assert rate == 48000 and pcm.size == 1600 and seconds == 0.1


def test_resampling():
    same = StreamResampler(16000, 16000)
    data = np.ones(10, np.float32)
    assert same.ratio == 1.0 and same.process(data).size == 10
    down = StreamResampler(48000, 16000)
    assert down.ratio == pytest.approx(1 / 3)
    assert down.process(np.zeros(0)).size == 0
    total = sum(down.process(np.ones(n, np.float32)).size for n in (1, 1, 1, 2, 960))
    assert 300 <= total <= 325
    assert resample(data, 16000).size == 10
    assert resample(np.ones(480, np.float32), 48000).size == 160
    assert resample(np.ones(3, np.float32), 16000, 48000).size == 9
    assert resample(np.ones(1, np.float32), 48000).size == 0


def test_levels():
    assert audio.levels(np.zeros(0)) == (0.0, 0.0)
    peak, rms = audio.levels(np.array([0.5, -0.5], np.float32))
    assert peak == 0.5 and rms == 0.5
    assert audio.level_ratio(0.0) == 0.0 and 0 < audio.level_ratio(0.1) <= 1


def test_ring_buffer():
    ring = AudioRing(max_seconds=1.0, sample_rate=10)
    assert ring.last(1).size == 0 and ring.since(0).size == 0
    ring.push(np.zeros(0))
    for i in range(5):
        ring.push(np.full(4, i, np.float32))
    assert ring.total == 20
    assert ring.last(0.4).tolist() == [4, 4, 4, 4]
    assert ring.last(0.2).size == 2 and ring.last(0.0).size == 0
    assert ring.since(18).tolist() == [4, 4] and ring.since(20).size == 0
    assert ring.since(0).size <= 12
    ring.clear()
    assert ring.last(1).size == 0


# ---------------------------------------------------------------- 按程序采集
def test_check_raises_with_hex():
    audio_process._check(0, "x")
    with pytest.raises(OSError, match="0x8000000"):
        audio_process._check(-2147483643, "x")


def test_window_app_list_survives_errors(monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows")

    def boom(*_a, **_k):
        raise OSError

    assert isinstance(audio_process.list_window_apps(), list)
    monkeypatch.setattr(ctypes, "WinDLL", boom)
    assert audio_process.list_window_apps() == []
    monkeypatch.setattr(audio_process, "os", SimpleNamespace(name="posix"))
    assert audio_process.list_window_apps() == []


def test_find_pid(monkeypatch):
    monkeypatch.setattr(audio_process, "_processes",
                        lambda: {7: (1, "game.exe"), 9: (7, "game.exe"), 1: (0, "explorer.exe")})
    assert audio_process.find_pid("Game.exe") == 7
    assert audio_process.find_pid("nope.exe") is None


@pytest.mark.skipif(os.name != "nt", reason="COM")
def test_com_plumbing():
    with audio_process._com():
        guid = audio_process._guid(audio_process._IID_AUDIO_CLIENT)
        assert any(guid.data)
    handler = audio_process._CompletionHandler()
    query, _add, _release, completed = handler._funcs
    out = ctypes.cast((ctypes.c_void_p * 1)(), ctypes.POINTER(ctypes.c_void_p))
    iid = audio_process._guid(audio_process._HANDLER_IIDS[0])
    assert query(handler.pointer, ctypes.addressof(iid), out) == 0
    other = audio_process._guid(audio_process._IID_AUDIO_CLIENT)
    assert query(handler.pointer, ctypes.addressof(other), out) != 0
    assert completed(None, None) == 0 and handler.done.is_set()


@pytest.mark.skipif(os.name != "nt", reason="COM")
def test_capture_of_missing_process_fails_cleanly():
    stop = threading.Event()
    stop.set()
    with pytest.raises(OSError):
        audio_process.capture(0, lambda _p: None, stop, lambda: True)


def test_process_stream_reports_capture_errors(monkeypatch):
    monkeypatch.setattr(audio_process, "supported", lambda: False)
    with pytest.raises(RuntimeError):
        audio_process.ProcessStream("a.exe", lambda _c: None, 1024)
    monkeypatch.setattr(audio_process, "supported", lambda: True)
    monkeypatch.setattr(audio_process, "FIND_INTERVAL_S", 0.01)
    def fail(*_a, **_k):
        raise OSError("denied")

    monkeypatch.setattr(audio_process, "capture", fail)
    stream = audio_process.ProcessStream("a.exe", lambda _c: None, 1024, finder=lambda _e: 5,
                                         capturer=fail)
    stream.start()
    deadline = time.time() + 3
    while not stream.error and time.time() < deadline:
        time.sleep(0.01)
    stream.stop()
    assert stream.error == "denied"


# ---------------------------------------------------------------- 热键
@pytest.mark.parametrize("spec", ["", "ctrl+", "ctrl+nosuchkey"])
def test_bad_hotkeys(spec):
    with pytest.raises(HotkeyError):
        hotkey.parse_hotkey(spec)


def test_format_and_canonical():
    assert "Win" in hotkey.format_hotkey("win+a")
    assert hotkey.format_hotkey("???") == "???"
    assert hotkey.format_hotkey("ctrl+;")
    assert hotkey.canonical("Ctrl+A") == hotkey.canonical("control+a")
    assert hotkey.canonical("???") != hotkey.canonical("ctrl+a")
    error = HotkeyError("m", spec="a", owner="o", code=5)
    assert (error.spec, error.owner, error.code) == ("a", "o", 5)


@pytest.mark.skipif(os.name != "nt", reason="Win32")
def test_process_table(monkeypatch):
    table = hotkey.process_table()
    assert table and hotkey.running_processes()

    def boom(*_a, **_k):
        raise OSError

    monkeypatch.setattr(ctypes, "WinDLL", boom)
    assert hotkey.process_table() == {}


class User32:
    def __init__(self, register=True, messages=()):
        self.register = register
        self.messages = list(messages)
        self.log: list[str] = []

    def RegisterHotKey(self, *_a):
        return self.register

    def GetMessageW(self, ref, *_a):
        if not self.messages:
            return 0
        ref._obj.message = self.messages.pop(0)
        ref._obj.wParam = 0xB001
        return 1

    def UnregisterHotKey(self, *_a):
        self.log.append("unregister")

    def PostThreadMessageW(self, *_a):
        self.log.append("quit")

    def GetAsyncKeyState(self, _vk):
        return 0


def hotkey_thread(user32, callback=lambda: None):
    cls = next(c for c in vars(hotkey).values()
               if isinstance(c, type) and issubclass(c, threading.Thread)
               and hasattr(c, "wait_ready") and hasattr(c, "_wait_release"))
    thread = cls("ctrl+a", callback)
    thread._user32 = user32
    thread._kernel32 = SimpleNamespace(GetCurrentThreadId=lambda: 1)
    return thread


@pytest.mark.skipif(os.name != "nt", reason="Win32")
def test_hotkey_thread_delivers_and_stops():
    fired: list[int] = []

    def callback():
        fired.append(1)
        raise RuntimeError("callback errors are swallowed")

    user32 = User32(messages=[hotkey.WM_HOTKEY])
    thread = hotkey_thread(user32, callback)
    thread.run()
    assert fired == [1] and "unregister" in user32.log
    thread.stop(wait=0)
    assert user32.log[-1] == "quit" or user32.log[-1] == "unregister"


@pytest.mark.skipif(os.name != "nt", reason="Win32")
def test_hotkey_already_taken(monkeypatch):
    monkeypatch.setattr(hotkey, "owner_of", lambda *_a: "Other")
    thread = hotkey_thread(User32(register=False))
    thread.run()
    with pytest.raises(HotkeyError) as info:
        thread.wait_ready()
    assert info.value.owner == "Other"
