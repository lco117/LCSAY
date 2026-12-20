"""本机接口、回放播放器、桌宠运动、窗口探测的边角分支。"""

from __future__ import annotations

import json
import random

import numpy as np
import pytest
from test_local_api import TOKEN, call

from lcsay import local_api, pet_brain, playback
from lcsay.history_store import HistoryStore


# ---------------------------------------------------------------- 本机接口
def test_local_api_errors(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        local_api.ApiServer(local_api.LiveFeed(), "short")
    mode = [None]

    def translate(text, _s, _d):
        if mode[0]:
            raise mode[0]
        return text

    store = HistoryStore(tmp_path)
    controls: list = []
    server = local_api.ApiServer(
        local_api.LiveFeed(), TOKEN, translate=translate, history=lambda: store,
        history_allowed=lambda: True, control=lambda *a: controls.append(a),
        control_allowed=lambda: True)
    server.start(0)
    auth = {"Authorization": f"Bearer {TOKEN}"}

    def post(path, body):
        raw = body if isinstance(body, (bytes, str)) else json.dumps(body)
        return call(server, "POST", path, body=raw, headers=auth)[0]

    try:
        assert post("/nothing", {}) == 404
        assert call(server, "GET", "/nothing", headers=auth)[0] == 404
        assert post("/translate", "not json") == 400
        assert post("/translate", "[1]") == 400
        assert post("/translate", "") == 400
        assert post("/translate", {}) == 400
        assert post("/translate", {"text": " ", "target_lang": "JA"}) == 400
        assert post("/translate", {"text": "a"}) == 400
        assert post("/translate", {"text": ["a", "b"], "target_lang": "JA"}) == 200
        mode[0] = ValueError("unknown language")
        assert post("/translate", {"text": "a", "target_lang": "JA"}) == 400
        mode[0] = RuntimeError("down")
        assert post("/translate", {"text": "a", "target_lang": "JA"}) == 502
        assert post("/v1/say", {"text": ""}) == 400
        assert post("/v1/say", {"text": "hi"}) == 200
        assert post("/v1/action", {"action": "nope"}) == 400
        assert post("/v1/action", {"action": next(iter(local_api.ACTIONS))}) == 200
        assert call(server, "GET", "/v1/sessions?limit=abc", headers=auth)[0] == 200
        assert call(server, "GET", "/v1/sessions/0000", headers=auth)[0] == 404
        monkeypatch.setattr(store, "sessions", lambda **_k: 1 / 0)
        assert call(server, "GET", "/v1/sessions", headers=auth)[0] == 500
        monkeypatch.setattr(server.feed, "subscribe", lambda: None)
        assert call(server, "GET", "/events", headers=auth)[0] == 429
        server.translate = None
        assert post("/translate", {"text": "a", "target_lang": "JA"}) == 503
        server.control_allowed = lambda: False
        assert post("/v1/say", {"text": "hi"}) == 403
    finally:
        server.stop()
        server.stop()
        store.close()


def test_live_feed_limits():
    feed = local_api.LiveFeed()
    queues = [feed.subscribe() for _ in range(local_api.SUBSCRIBERS)]
    assert feed.subscribe() is None
    feed.unsubscribe(queues[0])
    feed.unsubscribe(queues[0])
    feed.close()


# ---------------------------------------------------------------- 回放
class Stream:
    broken = False

    def __init__(self, *_a, **_kw):
        pass

    def start(self):
        if Stream.broken:
            raise OSError("no device")

    def stop(self):
        raise OSError("already")

    close = abort = stop


def test_player_failures(monkeypatch):
    Stream.broken = False
    player = playback.Player(opener=lambda _cb: Stream())
    pcm = np.zeros(1600, np.float32)
    assert player.duration == 0
    assert player.play(pcm)
    player.pause()
    player.resume()
    assert player.set_device(player.device)
    assert player.set_device("另一个")
    Stream.broken = True
    assert not player.set_device("坏的")
    assert not player.play(pcm)
    assert player.set_device("空闲时换")
    player.stop()
    assert not player.start_monitor("", mic_factory=lambda *_a, **_k: Stream())
    Stream.broken = False
    assert player.start_monitor("", mic_factory=lambda _d, push, **_k: (
        push(np.ones(4, np.float32)), Stream())[1])
    player.stop_monitor()

    from lcsay import audio

    monkeypatch.setattr(audio, "list_output_devices", lambda: [{"name": "a", "index": 3}])
    assert playback.output_index("") is None
    assert playback.output_index("a") == 3
    assert playback.output_index("z") is None


# ---------------------------------------------------------------- 桌宠
@pytest.mark.parametrize("gravity", [True, False])
def test_pet_brain_bounces_around_windows(gravity):
    brain = pet_brain.PetBrain(rng=random.Random(3))
    brain.size = (100.0, 100.0)
    brain.gravity = gravity
    brain.wraps = 2
    area = pet_brain.Area(0, 0, 1000, 700)
    brain.obstacles = [pet_brain.Obstacle(1, 300, 300, 700, 500),
                       pet_brain.Obstacle(2, 100, 500, 900, 650)]
    brain.x, brain.y = 450, 0
    now = 0.0

    def run(seconds):
        nonlocal now
        for _ in range(int(seconds / 0.05)):
            now += 0.05
            brain.tick(now, 0.05, area)
            brain.mood(now)
            brain.pose(now) if hasattr(brain, "pose") else None

    run(3)
    for dx, dy in ((900, -900), (-900, 900), (4000, 0), (0, -4000), (0, 4000)):
        brain.drag_start(now)
        brain.drag_to(450, 100)
        brain.drag_to(450 + dx * 0.05, 100 + dy * 0.05, 0.05)
        run(0.1)
        brain.drag_end(now)
        run(2)
    brain.free_fall(now, area)
    run(4)
    brain.y = area.bottom
    brain.x = 10
    brain.wraps = 0
    brain.free_fall(now, area)
    run(2)
    brain.obstacles = []
    brain.wander = True
    run(60)
    brain.sleep_now(now)
    run(1)
    brain.set_mic(True, now, 0.5)
    brain.set_speaker(True, now)
    run(1)
    brain.set_mic(False, now)
    brain.set_speaker(False, now)
    for name in ("poke", "pet", "cheer", "wave", "error"):
        getattr(brain, name)(now)
        run(0.3)
    brain.caption(now)
    run(0.2)
    brain.caption(now, final=True)
    brain.translated(now, "speaker")
    run(0.2)
    for name in (*list(pet_brain.ACT_POSES)[:40], "nosuch"):
        brain.act(name, now, 0.2)
        run(0.25)
    assert area.left - 100 <= brain.x <= area.right + 100


def test_window_probe_is_read_only_and_safe(monkeypatch):
    from lcsay.ui.pet import winrects

    assert isinstance(winrects.obstacles(0, 0, 1920, 1080, 1.0, set()), list)
    monkeypatch.setattr(winrects, "_raw", lambda _s: [(1, (10, 10, 500, 400)),
                                                      (2, (9000, 0, 9500, 300))])
    assert len(winrects.obstacles(0, 0, 1920, 1080, 0, set())) <= 2

    def broken(_skip):
        raise OSError

    monkeypatch.setattr(winrects, "_raw", broken)
    assert winrects.obstacles(0, 0, 10, 10, 1.0, set()) == []
    monkeypatch.setattr(winrects.os, "name", "posix")
    assert winrects.obstacles(0, 0, 10, 10, 1.0, set()) == []


def test_player_cable_copy_follows_and_falls_back(monkeypatch):
    from lcsay import audio

    Stream.broken = False
    player = playback.Player(opener=lambda _cb: Stream())
    pcm = np.zeros(1600, np.float32)
    monkeypatch.setattr(audio, "list_output_devices", lambda: [{"name": "扬声器", "index": 1}])
    assert playback.cable_output_index() is None
    assert player.play(pcm, cable=True) and player.cable_failed       # 没装：照放给自己
    monkeypatch.setattr(audio, "list_output_devices", lambda: [
        {"name": "扬声器", "index": 1},
        {"name": "CABLE Input (VB-Audio Virtual Cable)", "index": 7}])
    assert playback.cable_output_index() == 7
    seen: list = []

    class Out(Stream):
        def __init__(self, *_a, **kw):
            seen.append(kw.get("device"))

        def stop(self):
            pass

        close = abort = stop

    import sys
    import types

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(OutputStream=Out))
    assert player.play(pcm, cable=True) and not player.cable_failed and seen == [7]
    player.seek(0.05)
    assert player._mpos == player._pos > 0                              # 两路一起跳
    player.stop()
    assert player._mirror is None
