import threading
import time
from types import SimpleNamespace

import numpy as np

from lcsay import app_relay


def test_mix_sums_and_clips():
    a, b = app_relay._Feed(), app_relay._Feed()
    a.put(np.full(4, 0.7, dtype=np.float32))
    b.put(np.full(4, 0.7, dtype=np.float32))
    out = app_relay.mix([a, b], 6, 1.0)
    assert out.tolist() == [1.0, 1.0, 1.0, 1.0, 0.0, 0.0]          # 超出截到 1，不够的补静音
    assert app_relay.mix([a], 2, 1.0).tolist() == [0.0, 0.0]


def test_feed_drops_oldest_when_too_far_behind():
    feed = app_relay._Feed()
    for i in range(10):
        feed.put(np.full(app_relay.RATE // 4, i, dtype=np.float32))     # 每块 0.25 秒
    got = feed.take(app_relay.RATE // 4)
    assert got[0] >= 8                                  # 最老的被丢了，不会越拖越晚


def test_relay_follows_selected_apps_only(monkeypatch):
    settings = SimpleNamespace(relay_apps=["cloudmusic.exe"], relay_gain=100.0, relay_output="")
    seen, opened = [], []
    started = threading.Event()

    def capturer(pid, put, stop, alive):
        seen.append(pid)
        put(np.tile(np.array([1.0, 0.5], dtype=np.float32), 480))      # 10 ms 交错双声道
        started.set()
        stop.wait(2)

    class Stream:
        def start(self): opened.append("start")
        def stop(self): opened.append("stop")
        def close(self): opened.append("close")

    relay = app_relay.AppRelay(lambda: settings, capturer=capturer,
                               finder=lambda exe: 42 if exe == "cloudmusic.exe" else None,
                               opener=lambda cb, name: Stream())
    monkeypatch.setattr(app_relay.audio_process, "can_relay", lambda: True)
    relay.apply()
    assert started.wait(3) and seen == [42] and opened == ["start"]
    out = np.zeros((480, 2), dtype=np.float32)
    relay._fill(out, 480, None, None)
    assert np.allclose(out, 0.75)                       # 左右平均，10 ms 还是 10 ms
    relay._fill(out, 480, None, None)
    assert not out.any()                                # 没有多出来的：不会变慢、变低
    settings.relay_apps = []
    relay.apply()
    time.sleep(0.1)
    assert opened[-2:] == ["stop", "close"]
    relay.close()


def _slow_relay(apps):
    gate, opened = threading.Event(), []

    class Stream:
        def start(self): opened.append(threading.current_thread().name)
        def stop(self): pass
        def close(self): opened.append("close")

    def opener(_cb, _name):
        gate.wait(5)                                    # 初始化声卡、打开 CABLE 很慢
        return Stream()

    settings = SimpleNamespace(relay_apps=apps, relay_gain=100.0, relay_output="")
    relay = app_relay.AppRelay(lambda: settings, capturer=lambda *_a: None,
                               finder=lambda _exe: None, opener=opener)
    return relay, gate, opened


def test_start_does_not_block_the_caller(monkeypatch):
    monkeypatch.setattr(app_relay.audio_process, "can_relay", lambda: True)
    relay, gate, opened = _slow_relay(["a.exe"])
    relay.start()
    assert opened == []                                 # 声卡还没打开，调用方已经往下走了
    gate.set()
    for _ in range(100):
        if opened:
            break
        time.sleep(0.02)
    assert opened == ["relay-start"]
    relay.close()
    assert opened[-1] == "close"


def test_nothing_selected_or_already_closed_opens_nothing(monkeypatch):
    monkeypatch.setattr(app_relay.audio_process, "can_relay", lambda: True)
    relay, gate, opened = _slow_relay([])
    gate.set()
    relay.start()
    relay, gate, opened = _slow_relay(["a.exe"])
    gate.set()
    relay.close()
    relay.apply()                                       # 退出之后后台才轮到它
    assert opened == []


def test_building_the_engine_does_not_touch_the_sound_card(monkeypatch, tmp_path):
    """建引擎在界面线程里、主窗口出来之前：这里开声卡会让每次启动都多等一两秒。"""
    from lcsay.engine import Engine
    from lcsay.settings import Settings

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    called = []
    monkeypatch.setattr(app_relay.AppRelay, "apply", lambda self: called.append(1))
    settings = Settings(relay_apps=["a.exe"])
    engine = Engine(lambda: settings, on_event=lambda *_a: None)
    assert called == []
    engine.relay.close()
