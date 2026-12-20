"""OSCQuery：说明内容、HTTP 应答、静音联动自动挑端口（不做真正的广播）。"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from lcsay import oscquery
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


def test_vrsystem_only_advertised_when_wanted():
    assert "tracking" not in oscquery.tree()["CONTENTS"]
    oscquery.set_vrsystem(True)
    try:
        assert oscquery.lookup("/tracking/vrsystem/leftwrist/pose")["TYPE"] == "ffffff"
    finally:
        oscquery.set_vrsystem(False)
    assert oscquery.lookup("/tracking/vrsystem") is None
