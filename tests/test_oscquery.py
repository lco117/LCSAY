"""OSCQuery：说明内容、HTTP 应答、静音联动自动挑端口（不做真正的广播）。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from lcsay import oscquery
from lcsay.oscquery import MutePoller, MuteState
from lcsay.settings import Settings


def get(port: int, path: str) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}{path}", timeout=3) as response:
        return json.load(response)


def test_http_describes_the_port_and_the_wanted_parameters():
    service = oscquery.QueryService(12345, advertise=False)
    try:
        info = get(service.http_port, "/?HOST_INFO")
        assert (info["OSC_IP"], info["OSC_PORT"], info["OSC_TRANSPORT"]) == (
            "127.0.0.1", 12345, "UDP")
        params = get(service.http_port, "/")["CONTENTS"]["avatar"]["CONTENTS"]["parameters"]
        assert params["CONTENTS"]["MuteSelf"]["TYPE"] == "T"
        assert get(service.http_port, "/avatar/parameters/MuteSelf")["ACCESS"] == 2
        with pytest.raises(urllib.error.HTTPError):
            get(service.http_port, "/nope")
    finally:
        service.close()


def test_mute_sync_picks_a_free_port_and_receives_there(qtbot, monkeypatch):
    pytest.importorskip("PySide6")
    from pythonosc.udp_client import SimpleUDPClient

    from lcsay.ui.context import AppContext
    from lcsay.ui.mute_sync import MuteSyncController

    real = oscquery.QueryService
    monkeypatch.setattr(oscquery, "QueryService",
                        lambda port, on_fail=None: real(port, on_fail, advertise=False))
    ctx = AppContext(Settings(mode="mute"))
    sync = MuteSyncController(ctx)
    heard: list[bool] = []
    ctx.bridge.engine_event.connect(
        lambda name, data: heard.append(data["muted"]) if name == "mute_self" else None)
    sync.start()
    try:
        assert sync.query is not None and sync.listener is not None
        port = get(sync.query.http_port, "/?HOST_INFO")["OSC_PORT"]
        assert port == sync.listener.bound_port != 9001
        SimpleUDPClient("127.0.0.1", port).send_message("/avatar/parameters/MuteSelf", False)
        qtbot.waitUntil(lambda: heard == [False], timeout=3000)
    finally:
        sync.stop()
    assert sync.query is None and sync.listener is None


# ---------------------------------------------------------------- 推送和主动问共用一份状态
def test_asking_never_repeats_what_was_already_pushed():
    seen: list[bool] = []
    state = MuteState(seen.append)
    state.pushed(False)
    assert state.ask(lambda: False) is False and seen == [False]
    state.pushed(False)                                     # 换模型会重发一遍
    assert seen == [False]
    state.ask(lambda: True)                                 # 推送丢了一次：靠主动问补上
    state.pushed(True)
    state.pushed(False)
    assert seen == [False, True, False]


def test_a_push_during_the_question_wins():
    seen: list[bool] = []
    state = MuteState(seen.append)

    def slow_read() -> bool:
        state.pushed(False)                                 # 问的工夫里刚好开麦
        return True                                         # 问到的是开麦之前的

    state.ask(slow_read)
    assert seen == [False]


def test_starting_over_reports_the_current_state_again():
    seen: list[bool] = []
    state = MuteState(seen.append)
    state.pushed(False)
    state.forget()
    state.ask(lambda: None)                                 # 游戏没开：什么都不知道
    state.ask(lambda: False)
    assert seen == [False, False]


def test_poller_reports_the_first_reading_and_nothing_after_close(monkeypatch):
    seen: list[bool] = []
    asked = threading.Event()
    monkeypatch.setattr(oscquery, "CHECK_EVERY", 0.02)
    monkeypatch.setattr(oscquery, "FIND_EVERY", 0.02)
    monkeypatch.setattr(oscquery, "find_vrchat_ports", lambda: [1234])
    answers = iter([False, False, None, False])             # 中间断了一次：重新找

    def read(_port: int) -> bool | None:
        answer = next(answers, "end")
        if answer == "end":
            asked.set()
            return False
        return answer

    monkeypatch.setattr(oscquery, "read_mute", read)
    poller = MutePoller(MuteState(seen.append))
    assert asked.wait(5)
    poller.close()
    poller._thread.join(5)
    assert seen == [False]
    monkeypatch.setattr(oscquery, "read_mute", lambda _port: True)
    assert poller._read() is None                           # 已经关了：晚到的结果不算


def test_vrsystem_only_advertised_when_wanted():
    assert "tracking" not in oscquery.tree()["CONTENTS"]
    oscquery.set_vrsystem(True)
    try:
        assert oscquery.lookup("/tracking/vrsystem/leftwrist/pose")["TYPE"] == "ffffff"
    finally:
        oscquery.set_vrsystem(False)
    assert oscquery.lookup("/tracking/vrsystem") is None
