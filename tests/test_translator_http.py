"""翻译请求走 httpx 直连：请求形状、错误处理、不做隐式重试。"""

from __future__ import annotations

import json

import httpx
import pytest

from lcsay import translator_net
from lcsay.settings import Settings
from lcsay.translator import (
    LLMTranslator,
    TranslatorConfig,
    TranslatorError,
    _http_client,
    _is_disconnect,
)


def _translator(handler, **cfg) -> LLMTranslator:
    tr = LLMTranslator(TranslatorConfig(base_url="https://example.test/v1/", api_key="k", **cfg))
    headers = dict(tr._http.headers)
    tr._http.close()
    tr._http = httpx.Client(transport=httpx.MockTransport(handler), headers=headers)
    return tr


def _ok(content: str = "こんにちは") -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": f" {content} "}}],
                                     "usage": {"total_tokens": 3}})


def test_request_shape_matches_openai_protocol():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return _ok()

    tr = _translator(handler, user_agent="lcsay-test", model="m", reasoning_effort="none")
    assert tr._chat([{"role": "user", "content": "你好"}]) == "こんにちは"
    request = seen[0]
    assert str(request.url) == "https://example.test/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer k"
    assert request.headers["User-Agent"] == "lcsay-test"
    body = json.loads(request.content)
    assert body["model"] == "m" and body["reasoning_effort"] == "none"
    assert body["messages"][0]["content"] == "你好"
    assert tr.last_usage == {"total_tokens": 3}


@pytest.mark.parametrize("status", [400, 412, 429, 500])
def test_http_errors_fail_once_without_retry(status):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(status, text="nope")

    with pytest.raises(TranslatorError, match=str(status)):
        _translator(handler)._chat([])
    assert len(calls) == 1


def test_dropped_connection_is_retried_once_but_timeout_is_not():
    calls = []

    def dropped(request):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.RemoteProtocolError("server disconnected", request=request)
        return _ok("ok")

    tr = _translator(dropped)
    assert tr._chat([]) == "ok" and tr.reconnects == 1
    assert _is_disconnect(httpx.ConnectTimeout("t")) is False
    assert _is_disconnect(httpx.ReadTimeout("t")) is False


def _refuse(request):
    raise httpx.ConnectError("[WinError 10061]", request=request) from ConnectionRefusedError()


def test_refused_port_fails_at_once_and_rests_a_moment(monkeypatch):
    """端口没人听（本地服务、代理没开）：不重连，接下来几秒也不再去撞，原文好马上发出去。"""
    calls = []

    def handler(request):
        calls.append(1)
        return _refuse(request) if len(calls) == 1 else _ok("ok")

    monkeypatch.setattr(translator_net, "getproxies", dict)
    now = [100.0]
    monkeypatch.setattr(translator_net.time, "monotonic", lambda: now[0])
    tr = _translator(handler)
    assert tr.translate_window("你好") is None
    assert tr.last_window_reason == "connect" and "example.test:443" in tr.last_error
    assert tr.translate_window("你好") is None and len(calls) == 1      # 没有再发请求
    now[0] += translator_net.REFUSED_REST_S + 0.1
    assert tr.translate_window("你好") == ("你好", "ok")                 # 开起来了就自己恢复


def test_refused_reason_names_the_proxy_or_the_service(monkeypatch):
    refused = httpx.ConnectError("x")
    refused.__cause__ = ConnectionRefusedError()
    monkeypatch.setattr(translator_net, "getproxies", lambda: {"https": "http://127.0.0.1:7897"})
    monkeypatch.setattr(translator_net, "proxy_bypass", lambda _host: False)
    watch = translator_net.PortWatch
    assert "127.0.0.1:8123" in watch("http://127.0.0.1:8123/v1").refused(refused)
    assert watch("https://a.test/v1", "http://127.0.0.1:1080").refused(refused).startswith("代理")
    assert watch("https://a.test/v1").refused(refused).startswith("系统代理 127.0.0.1:7897")
    # 远处的服务器超时、握手被断，不算「端口没人听」
    monkeypatch.setattr(translator_net, "getproxies", dict)
    remote = watch("https://a.test/v1")
    assert remote.refused(httpx.ConnectTimeout("t")) == "" and remote.refused(
        httpx.ConnectError("ssl eof")) == "" and remote.down() == ""
    assert remote.timeout(12.0) == 12.0
    assert watch("http://127.0.0.1:8123/v1").timeout(12.0).connect == 1.0


@pytest.mark.parametrize("payload", [{}, {"choices": []}, {"choices": [{"x": 1}]}, []])
def test_malformed_response_is_a_translator_error(payload):
    with pytest.raises(TranslatorError):
        _translator(lambda request: httpx.Response(200, json=payload))._chat([])


@pytest.mark.parametrize(("url", "proxy", "expected_proxy", "env"), [
    ("https://example.test/v1", "", None, True),                    # 关：跟随系统代理
    ("https://example.test/v1", "http://127.0.0.1:7897", "http://127.0.0.1:7897", False),
    ("http://127.0.0.1:8123/v1", "http://127.0.0.1:7897", None, False),
    ("http://192.168.1.5:8000/v1", "http://127.0.0.1:7897", None, False),
    ("http://nas:8000/v1", "http://127.0.0.1:7897", None, False),
    ("http://192.168.1.5:8000/v1", "", None, True),                 # 关：行为不变
])
def test_proxy_routing(monkeypatch, url, proxy, expected_proxy, env):
    seen: dict = {}
    monkeypatch.setattr(httpx, "Client", lambda **kw: seen.update(kw))
    _http_client(url, 5.0, proxy=proxy)
    assert seen["proxy"] == expected_proxy and seen["trust_env"] is env


def test_proxy_setting_is_off_by_default():
    s = Settings()
    assert s.translate_proxy == "" and s.translate_proxy_port == 7897
    s.translate_proxy_enabled = True
    assert s.translate_proxy == "http://127.0.0.1:7897"
