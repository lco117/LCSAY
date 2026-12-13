"""朗读服务的各种不顺：设备打不开、在线语音失败、没有本地声音、回环自检。"""

from __future__ import annotations

import queue
from types import SimpleNamespace

import numpy as np
import pytest

from lcsay import audio, tts, tts_online, tts_route
from lcsay.settings import Settings


def boom(*_a, **_k):
    raise RuntimeError("boom")


class Route:
    def __init__(self, *args):
        self.args = args
        self.mixer = tts_route.Mixer()
        self.monitoring = True
        self.closed = False
        self.silent_mic = False

    def stalled(self, _limit):
        return self.silent_mic

    def close(self):
        self.closed = True


DEVICES = {"output": [{"name": "Cable", "index": 1}], "input": [{"name": "Mic", "index": 2}]}


def make(**changes):
    settings = Settings(tts_enabled=True, tts_output="Cable", mic_device_name="Mic",
                        tts_passthrough=True, tts_to_others=True)
    for key, value in changes.items():
        setattr(settings, key, value)
    events: list = []
    kit = SimpleNamespace(
        route_factory=Route, devices=lambda kind: DEVICES[kind],
        synth=lambda *_a: (np.ones(800, np.float32) * 0.1, 16000),
        voices=lambda: [SimpleNamespace(id="v", lang="ja-JP", name="v")],
        edge=lambda *_a: iter([(np.ones(100, np.float32), 16000)] * 3),
        fish=lambda *_a: iter([(np.ones(48000, np.float32), 16000)]))
    service = tts.TtsService(lambda: settings, lambda n, p: events.append((n, p)), **vars(kit))
    service.cfg, service.events = settings, events
    return service


def names(service):
    return [n for n, _p in service.events]


@pytest.fixture(autouse=True)
def quick(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr("lcsay.playback.output_index", lambda _n: None)


def test_tone_and_idle_state():
    assert not tts.tone_present(np.zeros(10, np.float32), 16000)
    service = make()
    assert not service.speaking() and not service.suppressing_speaker
    service.apply_volume()
    service.stop_speaking()
    service._speak("x", 1)


def test_route_problems_are_reported_in_status():
    service = make(tts_output="Gone")
    service._ensure_route()
    assert service.status[0] == "no_cable"
    service = make()
    service._devices = lambda kind: DEVICES["output"] if kind == "output" else []
    service._ensure_route()
    assert service.status == ("error", "mic")
    service = make()
    service._route_factory = boom
    service._ensure_route()
    assert service.status == ("error", "boom")
    service = make()
    service._ensure_route()
    route = service._route
    route.silent_mic = True
    service._ensure_route()
    assert route.closed and service.status == ("error", "mic")


def test_speaker_suppression_and_stop():
    service = make(speaker_device_name="Cable [Loopback]")
    service._ensure_route()
    route = service._route
    route.mixer.voice_until = 10**12
    assert service.suppressing_speaker
    route.mixer.voice_until, route.mixer.monitor_until = 0, 10**12
    assert service.suppressing_speaker and service.speaking()
    service.stop_speaking()
    service.cfg.tts_enabled, service.cfg.mic_passthrough_always = False, True
    service._ensure_route()


def test_speaking_online_and_local():
    service = make(tts_engine="edge", tts_target_lang="ja")
    service._ensure_route()
    service._route.mixer.say(np.zeros(tts_route.RATE * 60, np.float32), True)
    service._speak("你好", service._generation)
    service._warned_online = ""
    service._edge = boom
    service._speak("你好", service._generation)
    service._speak("你好", service._generation)
    assert names(service).count("tts_fallback") == 1
    service.cfg.tts_engine = "fish"
    service._speak("你好", service._generation)

    def half(*_a):
        yield np.ones(48000, np.float32), 16000
        raise RuntimeError("cut")

    service._fish = half
    service._warned_online = ""
    service._speak("你好", service._generation)
    service.cfg.tts_engine = "windows"
    service._voices = lambda: []
    service._speak("你好", service._generation)
    service._speak("你好", service._generation)
    assert names(service).count("tts_no_voice") == 1
    service._play(service._route, [(np.ones(8, np.float32), 16000)], -1, [])
    service.cfg.tts_to_others = service.cfg.tts_monitor = False
    service._speak("你好", service._generation)


def test_online_without_a_voice(monkeypatch):
    monkeypatch.setattr(tts_online, "edge_voice_for", lambda *_a: "")
    service = make()
    with pytest.raises(RuntimeError):
        service._online("edge", "x")


@pytest.mark.parametrize("has_mic", [True, False])
def test_loopback_self_check(monkeypatch, has_mic):
    service = make(mic_device_name="Mic" if has_mic else "")
    if not has_mic:
        service._devices = lambda _kind: []
    service._run_test()
    assert service.events[-1] == ("tts_test", {"ok": False})
    service._route = Route()

    class Mic:
        def __init__(self, _index, on_chunk):
            self.on_chunk = on_chunk

        def start(self):
            t = np.arange(16000) / 16000
            self.on_chunk((0.3 * np.sin(2 * np.pi * tts.TEST_HZ * t)).astype(np.float32))

        def stop(self):
            pass

    monkeypatch.setattr(audio, "MicStream", Mic)
    monkeypatch.setattr(tts, "time", SimpleNamespace(sleep=lambda _s: None, monotonic=lambda: 0.0))
    service._run_test()
    result = [p for n, p in service.events if n == "tts_test"][-1]
    assert result["ok"] and result["loop"] is has_mic


def test_worker_loop_survives_errors(monkeypatch):
    service = make()
    monkeypatch.setattr(tts, "POLL_S", 0.001)
    attempts = iter([boom, lambda: None, lambda: None, lambda: None])
    monkeypatch.setattr(service, "_ensure_route", lambda: next(attempts, lambda: None)())
    monkeypatch.setattr(service, "_speak", boom)
    monkeypatch.setattr(service, "_run_test", lambda: None)
    for job in (("say", "old", -1), ("say", "x", 0), ("test", "", 0), ("quit", "", 0),
                ("say", "left over", 0)):
        service._jobs.put(job)
    service._run()
    assert "tts_error" in names(service) and service.status == ("off", "")
    assert service._jobs.empty() and isinstance(service._jobs, queue.Queue)


def test_say_and_test_start_the_thread(monkeypatch):
    started: list = []
    monkeypatch.setattr(tts, "threading", SimpleNamespace(
        Thread=lambda **_k: SimpleNamespace(start=lambda: started.append(1),
                                            is_alive=lambda: False, join=lambda **_k: None),
        Lock=tts.threading.Lock))
    service = make()
    service.say("…")
    service.say("hi")
    service.test()
    service.close()
    service.sync()
    assert len(started) == 2
