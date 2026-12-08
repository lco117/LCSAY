"""本机实时接口：口令与 Host 校验、事件流、翻译、历史开关。"""

from __future__ import annotations

import http.client
import json
import threading
import time

import pytest

from lcsay import local_api
from lcsay.history_store import HistoryStore

TOKEN = local_api.new_token()


@pytest.fixture
def api(tmp_path):
    store = HistoryStore(tmp_path)
    sid = store.new_session()
    line = store.add_line(sid, "speaker", "こんばんは", ts=time.time(), seconds=1.0)
    store.add_translation(line, "晚上好")
    store.add_event(sid, "world", "猫咖", time.time(), 2)
    store.add_event(sid, "join", "别人的名字", time.time())
    allowed = {"history": False}
    server = local_api.ApiServer(
        local_api.LiveFeed(), TOKEN, translate=lambda t, s, d: f"{d}:{t}",
        history=lambda: store, history_allowed=lambda: allowed["history"])
    server.start(0)
    server.allowed, server.sid = allowed, sid
    yield server
    server.stop()
    store.close()


def call(server, method, path, body=None, host=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    all_headers = dict(headers or {})
    if host:
        all_headers["Host"] = host
    conn.request(method, path, body=body, headers=all_headers)
    reply = conn.getresponse()
    data = reply.read()
    conn.close()
    return reply.status, data, dict(reply.getheaders())


def test_everything_but_the_two_pages_needs_the_token(api):
    assert call(api, "GET", "/")[0] == 200
    assert call(api, "GET", "/overlay")[0] == 200
    for path in ("/v1/status", "/events", "/v1/recent", "/v1/sessions"):
        assert call(api, "GET", path)[0] == 401
        assert call(api, "GET", path + "?token=wrong")[0] == 401
    status, data, headers = call(api, "GET", f"/v1/status?token={TOKEN}")
    assert status == 200 and json.loads(data)["app"] == "LCSAY"
    assert not any(k.lower().startswith("access-control") for k in headers)
    assert call(api, "GET", "/v1/status",
                headers={"Authorization": f"Bearer {TOKEN}"})[0] == 200


def test_foreign_host_header_is_refused(api):
    assert call(api, "GET", f"/v1/status?token={TOKEN}", host="evil.example:80")[0] == 403
    assert call(api, "GET", "/", host="evil.example")[0] == 403


def test_translate_speaks_the_deeplx_shape(api):
    body = json.dumps({"text": "晚上好", "source_lang": "ZH", "target_lang": "JA"})
    assert call(api, "POST", "/translate", body)[0] == 401
    status, data, _ = call(api, "POST", f"/translate?token={TOKEN}", body.encode())
    reply = json.loads(data)
    assert status == 200 and reply["code"] == 200 and reply["data"] == "ja:晚上好"
    for bad in (b"not json", b'{"text":"x"}', b'{"text":"","target_lang":"JA"}'):
        assert call(api, "POST", f"/translate?token={TOKEN}", bad)[0] == 400
    huge = json.dumps({"text": "a" * 70000, "target_lang": "JA"}).encode()
    assert call(api, "POST", f"/translate?token={TOKEN}", huge)[0] == 413


def test_language_codes():
    assert local_api.lang_code("ZH-HANT", "") == "zh-Hant"
    assert local_api.lang_code("EN-US", "") == "en"
    assert local_api.lang_code("", "auto") == "auto"


def test_events_stream_and_recent(api):
    conn = http.client.HTTPConnection("127.0.0.1", api.port, timeout=5)
    conn.request("GET", f"/events?token={TOKEN}")
    reply = conn.getresponse()
    assert reply.status == 200
    for _ in range(100):
        if api.feed.subscribers:
            break
        time.sleep(0.02)
    api.feed.publish("caption", "mic", text="说到一半", final=False)
    api.feed.publish("translation", "mic", text="你好", translation="こんにちは")
    seen = []
    while len(seen) < 2:
        line = reply.readline().decode("utf-8")
        if line.startswith("data: "):
            seen.append(json.loads(line[6:]))
    assert [e["type"] for e in seen] == ["caption", "translation"]
    conn.close()
    _status, data, _ = call(api, "GET", f"/v1/recent?token={TOKEN}")
    assert [e["translation"] for e in json.loads(data)["items"]] == ["こんにちは"]


def test_slow_listener_loses_the_oldest_not_the_newest():
    feed = local_api.LiveFeed()
    items = feed.subscribe()
    for n in range(local_api.QUEUE_MAX + 10):
        feed.publish("translation", "mic", n=n)
    got = []
    while not items.empty():
        got.append(items.get_nowait()["n"])
    assert got[-1] == local_api.QUEUE_MAX + 9 and len(got) == local_api.QUEUE_MAX


def test_history_is_behind_its_own_switch_and_hides_the_roster(api):
    assert call(api, "GET", f"/v1/sessions?token={TOKEN}")[0] == 403
    api.allowed["history"] = True
    status, data, _ = call(api, "GET", f"/v1/sessions?token={TOKEN}")
    assert status == 200 and json.loads(data)["sessions"][0]["id"] == api.sid
    status, data, _ = call(api, "GET", f"/v1/sessions/{api.sid}?token={TOKEN}")
    reply = json.loads(data)
    assert reply["lines"][0]["translation"] == "晚上好" and reply["worlds"][0]["name"] == "猫咖"
    assert "别人的名字" not in data.decode("utf-8")
    assert call(api, "GET", f"/v1/sessions/nope?token={TOKEN}")[0] == 404


def test_stop_ends_open_streams(api):
    conn = http.client.HTTPConnection("127.0.0.1", api.port, timeout=5)
    conn.request("GET", f"/events?token={TOKEN}")
    reply = conn.getresponse()
    done = threading.Event()
    threading.Thread(target=lambda: (reply.read(), done.set()), daemon=True).start()
    time.sleep(0.2)
    api.stop()
    assert done.wait(5)


def test_controller_follows_the_switch(qtbot, tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from lcsay.settings import Settings
    from lcsay.ui.context import AppContext
    from lcsay.ui.local_api_ctl import LocalApiController

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ctx = AppContext(Settings(api_port=0))
    ctx.settings.api_port = 0                       # 系统挑端口
    controller = LocalApiController(ctx, parent=ctx)
    controller.sync()
    assert not controller.running and not ctx.settings.api_token
    ctx.settings.api_enabled = True
    controller.sync()
    assert controller.running and len(ctx.settings.api_token) >= 16
    items = controller.feed.subscribe()
    controller._on_event("published", {"channel": "speaker", "src": "a", "dst": "b"})
    controller._on_event("caption", {"stable": "你", "tentative": "好", "final": False})
    assert items.get_nowait()["translation"] == "b" and items.get_nowait()["text"] == "你好"
    ctx.settings.api_enabled = False
    controller.sync()
    assert not controller.running


def test_control_is_off_until_allowed(api):
    done: list[tuple] = []
    api.control = lambda action, data: done.append((action, data))
    say = json.dumps({"text": " 等我一下 "}).encode()
    assert call(api, "POST", f"/v1/say?token={TOKEN}", say)[0] == 403
    assert call(api, "POST", "/v1/say", say)[0] == 401
    api.control_allowed = lambda: True
    assert call(api, "POST", f"/v1/say?token={TOKEN}", say)[0] == 200
    assert call(api, "POST", f"/v1/action?token={TOKEN}",
                json.dumps({"action": "toggle_mic"}).encode())[0] == 200
    assert done == [("say", {"text": "等我一下"}), ("toggle_mic", {})]
    for path, body in (("say", {"text": ""}), ("say", {"text": "x" * 501}), ("say", [1]),
                       ("action", {"action": "format_disk"}), ("action", {})):
        assert call(api, "POST", f"/v1/{path}?token={TOKEN}",
                    json.dumps(body).encode())[0] == 400
    assert len(done) == 2
    assert json.loads(call(api, "GET", f"/v1/status?token={TOKEN}")[1])["control"] is True


def test_control_events_cover_every_action():
    pytest.importorskip("PySide6")
    from lcsay.ui.local_api_ctl import CONTROL_EVENTS

    assert set(CONTROL_EVENTS) == {"say", *local_api.ACTIONS}


def test_deepl_codes_land_in_the_real_language_table():
    from lcsay.settings import LANG_NAMES

    for code in ("ZH", "ZH-HANS", "ZH-HANT", "ZH-TW", "EN-US", "EN-GB", "JA", "KO", "DE",
                 "FR", "ES", "RU", "PT-BR"):
        assert local_api.lang_code(code, "") in LANG_NAMES, code


def test_a_kept_alive_connection_dies_with_the_server(api):
    """换口令、关接口之后，旧连接不能接着用旧口令。"""
    done: list[str] = []
    api.control = lambda action, data: done.append(action)
    api.control_allowed = lambda: True
    conn = http.client.HTTPConnection("127.0.0.1", api.port, timeout=5)
    body = json.dumps({"action": "toggle_mic"}).encode()
    conn.request("POST", f"/v1/action?token={TOKEN}", body)
    reply = conn.getresponse()
    reply.read()
    assert reply.status == 200
    api.stop()
    try:
        conn.request("POST", f"/v1/action?token={TOKEN}", body)
        assert conn.getresponse().status == 503
    except (ConnectionError, http.client.HTTPException):
        pass                                        # 直接掐断也行
    finally:
        conn.close()
    assert done == ["toggle_mic"]


def test_nothing_is_imported_while_the_api_is_off():
    """默认关：启动界面不该把 http.server 带进来。"""
    pytest.importorskip("PySide6")
    import os
    import subprocess
    import sys

    code = ("import sys, lcsay.ui.local_api_ctl, lcsay.ui.widgets.local_api_card;"
            "print('lcsay.local_api' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60, env=dict(os.environ), check=True)
    assert out.stdout.strip() == "False"
