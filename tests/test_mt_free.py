"""免密钥翻译接口与默认引擎的自动切换。都不联网。"""

from __future__ import annotations

import httpx
import pytest

from lcsay import mt_fallback
from lcsay.mt_services import build_service
from lcsay.settings import ENGINE_INDEX, FREE_ENGINES, Settings
from lcsay.translator import LLMTranslator, TranslatorError, build_translator

PAGE = 'IG:"ABC" params_AbusePreventionHelper = [123,"tok",3600000]; data-iid="translator.5023"'


def _handler(request: httpx.Request) -> httpx.Response:
    host = request.url.host
    if host == "edge.microsoft.com":
        assert request.url.params["to"] == "ja"
        return httpx.Response(200, json=[{"translations": [{"text": "E"}]}])
    if host == "translate.volcengine.com":
        return httpx.Response(200, json={"translation": "V"})
    if host == "translate.googleapis.com":
        return httpx.Response(200, json=[[["G1", "a"], ["G2", "b"]], None, "zh"])
    if host == "www.bing.com":
        if request.method == "GET":
            return httpx.Response(200, text=PAGE)
        assert b"token=tok" in request.content and b"key=123" in request.content
        return httpx.Response(200, json=[{"translations": [{"text": "B"}]}])
    raise AssertionError(f"没料到的请求：{host}")


def _service(name: str):
    service = build_service(Settings(engine=name, source_lang="auto", target_lang="ja"))
    service._http = httpx.Client(transport=httpx.MockTransport(_handler))
    return service


@pytest.mark.parametrize(("name", "expected"), list(zip(FREE_ENGINES, ["E", "V", "G1G2", "B"],
                                                        strict=True)))
def test_free_engines_parse_their_answers(name, expected):
    service = _service(name)
    assert service.translate_window("你好") == ("你好", expected)
    assert name in FREE_ENGINES and service.check()


def test_volc_retries_random_500_and_refuses_unknown_targets():
    codes = [500, 500, 200]

    def flaky(request):
        return httpx.Response(codes.pop(0), json={"translation": "V"})

    service = _service("volc")
    service._http = httpx.Client(transport=httpx.MockTransport(flaky))
    assert service.translate_window("你好") == ("你好", "V") and not codes

    service.target_lang = "yue"                                 # 它会原样返回原文，不能发
    assert service.translate_window("你好") is None


def test_default_engine_falls_back_after_two_failures(monkeypatch):
    calls: list[str] = []
    down = [True]

    def primary(self, sentence):
        calls.append(sentence)
        if down[0]:
            self.last_window_reason = "http_412"
            return None
        self.last_window_reason = ""
        return (sentence, "默认")

    monkeypatch.setattr(LLMTranslator, "translate_window", primary)
    translator = build_translator(Settings(engine=ENGINE_INDEX, source_lang="zh",
                                           target_lang="ja"))
    assert isinstance(translator, mt_fallback.FallbackTranslator)
    translator._backups = [_service("edge")]
    notices: list[str] = []
    translator.on_notice = notices.append

    assert translator.translate_window("一") is None            # 第一次失败：让上层重试
    assert translator.translate_window("一") == ("一", "E")     # 第二次：备用接手
    assert translator.translate_window("二") == ("二", "E")
    assert calls == ["一", "一"] and len(notices) == 1          # 切换期间不再碰默认引擎

    down[0] = False
    mt_fallback.BREAKER.until = 0.0                             # 冷却时间到了
    assert translator.translate_window("三") == ("三", "默认")
    assert len(notices) == 2


def test_fallback_can_be_turned_off_and_partials_do_not_count(monkeypatch):
    plain = build_translator(Settings(mt_fallback_enabled=False))
    assert type(plain) is LLMTranslator

    def boom(self, sentence):
        self.last_window_reason = "timeout"
        return None

    monkeypatch.setattr(LLMTranslator, "translate_window", boom)
    translator = build_translator(Settings())
    translator.counts_failures = False
    for _ in range(4):
        assert translator.translate_window("半句") is None
    assert mt_fallback.BREAKER.fails == 0


def test_all_backups_down_still_reports_failure(monkeypatch):
    def boom(self, sentences):
        raise TranslatorError("HTTP 500")

    monkeypatch.setattr(LLMTranslator, "translate_batch", boom)
    translator = build_translator(Settings())
    with pytest.raises(TranslatorError):
        translator.translate_batch(["一"])
    with pytest.raises(TranslatorError):
        translator.translate_batch(["一"])
