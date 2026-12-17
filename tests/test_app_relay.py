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


def test_relay_follows_selected_apps_only():
    settings = SimpleNamespace(relay_apps=["cloudmusic.exe"], relay_gain=100.0, relay_output="")
    seen, opened = [], []
    started = threading.Event()

    def capturer(pid, put, stop, alive):
        seen.append(pid)
        put(np.ones(480, dtype=np.float32))
        started.set()
        stop.wait(2)

    class Stream:
        def start(self): opened.append("start")
        def stop(self): opened.append("stop")
        def close(self): opened.append("close")

    relay = app_relay.AppRelay(lambda: settings, capturer=capturer,
                               finder=lambda exe: 42 if exe == "cloudmusic.exe" else None,
                               opener=lambda cb, name: Stream())
    relay.apply()
    assert started.wait(3) and seen == [42] and opened == ["start"]
    out = np.zeros((480, 2), dtype=np.float32)
    relay._fill(out, 480, None, None)
    assert out[0].tolist() == [1.0, 1.0]
    settings.relay_apps = []
    relay.apply()
    time.sleep(0.1)
    assert opened[-2:] == ["stop", "close"]
    relay.close()
