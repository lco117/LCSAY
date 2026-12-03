"""DeepL / Google：请求形状、语言代码、错误说明、密钥不进日志与错误文案。"""

from __future__ import annotations

import json
import logging

import httpx
import pytest

from lcsay import i18n
from lcsay.mt_services import DeepLTranslator, GoogleTranslator, build_service
from lcsay.settings import ENGINE_DEEPL, ENGINE_GOOGLE, SECRET_FIELDS, Settings
from lcsay.translator import TranslatorError, build_translator

KEY = "secret-key-123"


@pytest.fixture(autouse=True)
def _chinese():
    previous = i18n.current_language()
    i18n.set_language("zh")
    yield
    i18n.set_language(previous)


def _mock(service, handler):
    service._http.close()
    service._http = httpx.Client(transport=httpx.MockTransport(handler))
    return service


def _deepl(handler, source="zh", target="ja", key=KEY):
    return _mock(DeepLTranslator(key, source, target), handler)


def _google(handler, source="zh", target="ja"):
    return _mock(GoogleTranslator(KEY, source, target), handler)


def _deepl_ok(*texts):
    return httpx.Response(200, json={"translations": [{"text": t} for t in texts]})


def _google_ok(*texts):
    return httpx.Response(200, json={"data": {"translations": [
        {"translatedText": t} for t in texts]}})


def test_deepl_request_shape_and_free_host():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return _deepl_ok(" こんにちは ")

    assert _deepl(handler).translate_window(["早上好"], "你好") == ("你好", "こんにちは")
    request = seen[0]
    assert str(request.url) == "https://api.deepl.com/v2/translate"
    assert request.headers["Authorization"] == f"DeepL-Auth-Key {KEY}"
    assert json.loads(request.content) == {
        "text": ["你好"], "target_lang": "JA", "source_lang": "ZH", "context": "早上好"}
    free = _deepl(handler, key=KEY + ":fx")
    free.translate_window([], "你好")
    assert str(seen[-1].url) == "https://api-free.deepl.com/v2/translate"


@pytest.mark.parametrize(("source", "target", "expected"), [
    ("auto", "en", (None, "EN-US")),
    ("ja", "zh", ("JA", "ZH-HANS")),
    ("en", "pt", ("EN", "PT-BR")),
])
def test_deepl_language_codes(source, target, expected):
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return _deepl_ok("x")

    _deepl(handler, source, target).translate_window([], "hello")
    assert (seen[0].get("source_lang"), seen[0]["target_lang"]) == expected


def test_google_request_shape_keeps_key_out_of_url():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return _google_ok("早安", "再见")

    out = _google(handler, "auto", "zh").translate_batch(["good morning", "bye"])
    assert out == [("good morning", "早安"), ("bye", "再见")]
    request = seen[0]
    assert str(request.url) == "https://translation.googleapis.com/language/translate/v2"
    assert request.headers["X-goog-api-key"] == KEY
    assert json.loads(request.content) == {
        "q": ["good morning", "bye"], "target": "zh-CN", "format": "text"}


def test_traditional_target_is_converted_locally():
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return _google_ok("软件")

    got = _google(handler, "en", "zh-Hant").translate_window([], "software")
    assert seen[0]["target"] == "zh-CN" and got is not None and got[1] == "軟體"
    calls: list[int] = []
    same = _google(lambda r: calls.append(1), "zh", "zh-Hant")      # 中文简转繁不发请求
    assert same.translate_window([], "软件") == ("软件", "軟體") and not calls


@pytest.mark.parametrize(("make", "status", "body", "needle"), [
    (_deepl, 403, {"message": "nope"}, "密钥无效"),
    (_deepl, 456, {}, "额度已用完"),
    (_deepl, 429, {}, "限流"),
    (_deepl, 400, {"message": "Value for 'target_lang' not supported."}, "不支持当前的语言组合"),
    (_google, 400, {"error": {"message": f"API key not valid: {KEY}"}}, "拒绝了请求"),
    (_google, 429, {"error": {"message": "slow down"}}, "slow down"),
])
def test_errors_are_explained_without_leaking_the_key(caplog, make, status, body, needle):
    service = make(lambda r: httpx.Response(status, json=body))
    with caplog.at_level(logging.DEBUG):
        assert service.translate_window([], "你好") is None
        assert service.warmup() == -1.0
    assert service.last_window_reason == "error"
    with pytest.raises(TranslatorError, match=needle) as caught:
        service.translate_batch(["你好"])
    assert KEY not in str(caught.value) and KEY not in caplog.text
    assert KEY not in service.last_error


def test_missing_key_fails_without_a_request():
    calls: list[int] = []
    service = _deepl(lambda r: calls.append(1), key="")
    with pytest.raises(TranslatorError, match="API Key"):
        service.check()
    assert not calls


def test_checks_send_no_text():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"character_count": 5, "character_limit": 500000})

    assert "5 / 500000" in _deepl(handler).check()
    _google(handler).check()
    assert [r.method for r in seen] == ["GET", "GET"]
    assert str(seen[0].url) == "https://api.deepl.com/v2/usage"
    assert str(seen[1].url) == "https://translation.googleapis.com/language/translate/v2/languages"
    assert all(not r.content for r in seen)


def test_dropped_connection_is_retried_once():
    calls: list[int] = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.RemoteProtocolError("server disconnected", request=request)
        return _deepl_ok("ok")

    service = _deepl(handler)
    assert service.translate_window([], "你好") == ("你好", "ok") and service.reconnects == 1


@pytest.mark.parametrize(("engine", "cls", "field"), [
    (ENGINE_DEEPL, DeepLTranslator, "deepl_api_key"),
    (ENGINE_GOOGLE, GoogleTranslator, "google_api_key"),
])
def test_engines_are_registered_with_their_own_secret(engine, cls, field):
    assert field in SECRET_FIELDS
    s = Settings()
    setattr(s, field, KEY)
    s.apply_engine_preset(engine)
    translator = build_translator(s)
    assert isinstance(translator, cls) and translator.api_key == KEY
    assert getattr(s, field) == KEY                 # 切预设不覆盖这两个密钥
    translator.close()
    build_service(s).close()
