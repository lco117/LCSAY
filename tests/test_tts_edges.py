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


def test_small_model_steps_aside_when_it_cannot_read_the_line():
    said: list[str] = []
    small = SimpleNamespace(close=lambda: None, stream=lambda text, lang, voice, _rate: (
        said.append(f"{lang}/{voice}:{text}") or iter([(np.ones(48000, np.float32), 24000)])))
    service = make(tts_engine="local", tts_target_lang="zh", tts_zh_voice="linxi")
    service._small = small
    local: list[str] = []
    service._voices = lambda: [SimpleNamespace(id="v", lang="zh-CN", name="v")]
    service._synth = lambda text, *_a: local.append(text) or (np.ones(800, np.float32), 16000)
    service._ensure_route()
    service._speak("你好", service._generation)
    service._speak("我在 VRChat 里", service._generation)
    service.cfg.tts_target_lang = "yue"                       # 不会说：直接用系统语音
    service._speak("早晨", service._generation)
    assert said == ["zh/linxi:你好"] and local == ["我在 VRChat 里", "早晨"]
    assert "tts_fallback" not in names(service)
    service.cfg.tts_target_lang = "zh"
    service._voices = lambda: []                              # 没有系统语音：硬念也比不出声好
    service._speak("我在 VRChat 里", service._generation)
    assert len(said) == 2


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
        service._stream("edge", "x")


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


# ---------------------------------------------------------------- 自己听的那一路
class Listener(Route):
    """记着自己听的那一路开在哪、断没断。"""

    def __init__(self, output, mic, monitor, use_monitor):
        super().__init__(output, mic, monitor, use_monitor)
        self.monitoring = use_monitor
        self.lost = False
        self.opened: list = []

    def monitor_lost(self):
        return self.lost

    def open_monitor(self, monitor):
        if self.lost == "broken":
            raise OSError("占用")
        self.opened.append(monitor)
        self.lost, self.monitoring = False, True


PHONES = {"name": "Headphones (A Long Enough Device Name)", "index": 5}


def listening(monkeypatch, **changes):
    monkeypatch.setitem(DEVICES, "output", [{"name": "Cable", "index": 1}, PHONES])
    service = make(tts_monitor=True, **changes)
    service._route_factory = Listener
    service._ensure_route()
    return service


def test_my_own_copy_goes_to_the_named_device_even_with_a_cut_name(monkeypatch):
    service = listening(monkeypatch, playback_device=PHONES["name"][:31])
    assert service._route.args == (1, 2, 5, True)
    assert service.listening == ("ok", PHONES["name"]) and service.status[0] == "ok"
    assert tts_route.find_output("Head", [PHONES]) is None        # 不够长的不是截短的名字


def test_a_missing_headphone_is_reported_instead_of_using_another_device(monkeypatch):
    service = listening(monkeypatch, playback_device="拔掉了")
    assert service._route.args == (1, 2, None, False)             # 送给对方的照常
    assert service.listening == ("missing", "拔掉了") and service.status[0] == "ok"
    service._listen_at = 0.0
    service._ensure_route()
    assert not service._route.opened and service.listening[0] == "missing"
    only_me = listening(monkeypatch, playback_device="拔掉了", tts_to_others=False,
                        tts_output="Gone")
    assert only_me._route is None and only_me.status == ("no_listen", "拔掉了")
    only_me._speak("x", 1)                                        # 不合成，也不出错


def test_my_own_copy_comes_back_by_itself(monkeypatch):
    service = listening(monkeypatch, playback_device=PHONES["name"])
    route = service._route
    route.lost = "broken"
    service._listen_at = 0.0
    service._ensure_route()
    assert service.listening == ("error", PHONES["name"])
    route.lost, service._listen_at = True, 0.0
    service._ensure_route()
    assert route.opened == [5] and service.listening[0] == "ok"
    assert service._route is route                                # 没动送给对方的那路


def test_playback_device_number_follows_a_changed_default(monkeypatch):
    """系统把默认设备排第一：启动后换过默认设备，启动时记下的序号就指着别的设备了。"""
    import sys

    from lcsay import playback

    listed = [{"name": "映射器", "hostapi": 0, "max_output_channels": 2},
              {"name": "A", "hostapi": 0, "max_output_channels": 2},
              {"name": "B", "hostapi": 0, "max_output_channels": 2},
              {"name": "B", "hostapi": 1, "max_output_channels": 2}]
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
        query_hostapis=lambda: [{"name": "MME"}, {"name": "Windows WASAPI"}],
        query_devices=lambda: listed, default=SimpleNamespace(device=(0, 1))))
    monkeypatch.setattr(audio, "_wave_out_names", lambda: ["A", "B"])
    assert [audio.live_output_index(n) for n in ("A", "B", "C", "")] == [1, 2, None, None]
    monkeypatch.setattr(audio, "_wave_out_names", lambda: ["B", "A", "新插的"])
    assert [audio.live_output_index(n) for n in ("A", "B", "新插的")] == [2, 1, None]
    assert playback.cable_output_index() is None
