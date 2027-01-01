"""VRChat 静音联动：本机发 OSC 消息 → 引擎 begin / end。"""

from __future__ import annotations

import socket
import time

import pytest
from pythonosc.udp_client import SimpleUDPClient

from lcsay.engine import EngineError
from lcsay.osc_in import MUTE_ADDRESS, MuteListener
from lcsay.oscquery import MuteState
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.mute_sync import DEBOUNCE_MS


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_listener_reports_changes_only():
    seen: list[bool] = []
    listener = MuteListener(0, MuteState(seen.append).pushed)
    try:
        client = SimpleUDPClient("127.0.0.1", listener.bound_port)
        client.send_message("/avatar/parameters/Viseme", 3)
        for value in (False, False, True, True, False):
            client.send_message(MUTE_ADDRESS, value)
            time.sleep(0.02)
        deadline = time.time() + 3
        while len(seen) < 3 and time.time() < deadline:
            time.sleep(0.02)
        assert seen == [False, True, False]
        with pytest.raises(OSError):
            MuteListener(listener.bound_port, seen.append)     # 端口占着就报错
    finally:
        listener.close()
    MuteListener(listener.bound_port, seen.append).close()      # 关掉后端口放出来了


class FakeEngine:
    def __init__(self) -> None:
        self.phase = "ready"
        self.calls: list[str] = []
        self.missing_model = False

    def begin(self) -> dict:
        self.calls.append("begin")
        if self.missing_model:
            raise EngineError("找不到模型")
        self.phase = "recording"
        return {"ok": True}

    def end(self) -> dict:
        self.calls.append("end")
        self.phase = "ready"
        return {"ok": True}


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    context = AppContext(Settings(mode="mute", osc_query=False, osc_listen_port=_free_port()))
    ensure_controllers(context)
    context.engine = FakeEngine()
    yield context
    context.mute_sync.stop()


def _send(ctx, muted: bool) -> None:
    SimpleUDPClient("127.0.0.1", ctx.settings.osc_listen_port).send_message(MUTE_ADDRESS, muted)


def test_unmute_begins_and_mute_ends(qtbot, ctx):
    sync = ctx.mute_sync
    assert sync.listener is None                                # 没 start 不占端口
    sync.start()
    engine = ctx.engine
    _send(ctx, False)
    qtbot.waitUntil(lambda: engine.phase == "recording", timeout=3000)
    _send(ctx, True)
    qtbot.waitUntil(lambda: engine.phase == "ready", timeout=3000)
    assert engine.calls == ["begin", "end"]


def test_quick_flicks_are_debounced(qtbot, ctx):
    ctx.mute_sync.start()
    emit = ctx.bridge.engine_event.emit
    for muted in (False, True, False, True):
        emit("mute_self", {"muted": muted})
    qtbot.wait(DEBOUNCE_MS * 3)
    assert ctx.engine.calls == []                               # 最后是静音：什么都不用做


def test_asking_the_game_again_does_not_undo_a_manual_stop(qtbot, ctx):
    """游戏里开麦后用热键停掉录音：过一会儿主动去问（还是开麦）不能又把录音打开。"""
    ctx.mute_sync.start()
    engine = ctx.engine
    _send(ctx, False)
    qtbot.waitUntil(lambda: engine.phase == "recording", timeout=3000)
    engine.end()
    ctx.mute_sync._mute_state().ask(lambda: False)
    qtbot.wait(DEBOUNCE_MS * 3)
    assert engine.calls == ["begin", "end"] and engine.phase == "ready"
    _send(ctx, True)
    qtbot.wait(DEBOUNCE_MS * 3)
    engine.begin()                                              # 静音后手动开的，也不会被停掉
    ctx.mute_sync._mute_state().ask(lambda: True)
    qtbot.wait(DEBOUNCE_MS * 3)
    assert engine.calls == ["begin", "end", "begin"] and engine.phase == "recording"


def test_waits_while_finalizing(qtbot, ctx):
    ctx.mute_sync.start()
    engine = ctx.engine
    engine.phase = "finalizing"
    ctx.bridge.engine_event.emit("mute_self", {"muted": False})
    qtbot.wait(DEBOUNCE_MS * 2)
    assert engine.calls == []
    engine.phase = "ready"
    qtbot.waitUntil(lambda: engine.calls == ["begin"], timeout=3000)


def test_missing_model_asks_once(qtbot, ctx):
    ctx.mute_sync.start()
    ctx.engine.missing_model = True
    seen: list[str] = []
    ctx.bridge.engine_event.connect(lambda name, _p: seen.append(name))
    ctx.bridge.engine_event.emit("mute_self", {"muted": False})
    qtbot.waitUntil(lambda: "mute_sync_done" in seen, timeout=3000)
    qtbot.wait(DEBOUNCE_MS * 2)
    assert seen.count("need_model") == 1 and ctx.engine.calls == ["begin"]


def test_switch_off_and_busy_port(qtbot, ctx):
    sync = ctx.mute_sync
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as taken:
        taken.bind(("127.0.0.1", ctx.settings.osc_listen_port))
        sync.start()
        assert sync.listener is None and str(ctx.settings.osc_listen_port) in sync.note
    ctx.save_now()                                              # 端口放出来后保存即重试
    assert sync.listener is not None
    ctx.settings.mode = "ptt"
    ctx.save_now()
    assert sync.listener is None and sync.note == ""


class FakePlugins:
    def __init__(self) -> None:
        self.listening = False
        self.got: list[tuple] = []

    def wants_osc(self) -> bool:
        return self.listening

    def osc_message(self, address: str, args: tuple) -> None:
        self.got.append((address, args))


def test_plugins_open_the_port_without_mute_sync(qtbot, ctx):
    ctx.settings.mode = "ptt"
    plugins = ctx.engine.plugins = FakePlugins()
    sync = ctx.mute_sync
    sync.start()
    assert sync.listener is None
    plugins.listening = True
    ctx.bridge.post("plugin_osc", {})
    assert sync.listener is not None and sync.note == ""
    client = SimpleUDPClient("127.0.0.1", ctx.settings.osc_listen_port)
    client.send_message("/avatar/parameters/Hat", 2)
    client.send_message(MUTE_ADDRESS, False)
    qtbot.waitUntil(lambda: len(plugins.got) == 2, timeout=3000)
    assert plugins.got == [("/avatar/parameters/Hat", (2,)), (MUTE_ADDRESS, (False,))]
    qtbot.wait(DEBOUNCE_MS * 2)
    assert ctx.engine.calls == []                               # 没选静音联动就不动麦克风
    ctx.settings.mode = "mute"
    ctx.save_now()
    assert sync.note != ""                                      # 端口接着用，说明补上
    ctx.settings.mode = "ptt"
    plugins.listening = False
    ctx.bridge.post("plugin_osc", {})
    assert sync.listener is None


def test_plugin_request_survives_a_save(qtbot, ctx):
    ctx.settings.mode = "ptt"
    ctx.mute_sync.start()
    ctx.mute_sync.request(True)
    ctx.save_now()
    qtbot.waitUntil(lambda: ctx.engine.calls == ["begin"], timeout=3000)
