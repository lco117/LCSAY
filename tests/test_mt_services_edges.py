"""机器翻译服务的出错分支：时限、限流、结构不认识、令牌失效。"""

from __future__ import annotations

import time

import httpx
import pytest

from lcsay import mt_services
from lcsay.translator import TranslatorError


def make(cls, handler, source="zh", target="ja", key="k"):
    service = cls(source_lang=source, target_lang=target, api_key=key)
    service._http.close()
    service._http = httpx.Client(transport=httpx.MockTransport(handler))
    return service


def answers(queue):
    def handler(request):
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return handler


def ok(data):
    return httpx.Response(200, json=data)


@pytest.mark.parametrize("name", ["EdgeTranslator", "VolcTranslator", "GtxTranslator",
                                  "BingTranslator", "DeepLTranslator", "GoogleTranslator"])
def test_every_service_reports_bad_answers(name):
    cls = getattr(mt_services, name)
    queue: list = []
    service = make(cls, answers(queue))
    for answer in (httpx.Response(429, text="<html>"), httpx.Response(403, json={"message": "k"}),
                   httpx.Response(200, text="not json"), ok(5), ok([]), ok({}), ok([{}]),
                   httpx.ConnectError("down")):
        queue[:] = [answer]
        assert service.translate_window("你好") is None
        try:
            out = service.translate_batch(["你好"])
        except TranslatorError:
            continue
        assert out == [("你好", "")]             # 结构认得但里面没内容
    assert service.translate_window(" ") is None
    assert service.translate_batch(["", " "]) == []
    queue[:] = [httpx.Response(500, text="x")]
    assert service.warmup() == -1.0
    service.preconnect()
    service.close()
    service._http = None
    service.close()


def test_deadline_and_missing_key():
    service = make(mt_services.GtxTranslator, answers([ok([[["訳"]]])]))
    service.deadline = time.monotonic() - 1
    assert service.translate_window("你好") is None
    service.deadline = time.monotonic() + 5
    assert service.translate_window("你好") == ("你好", "訳")
    nokey = make(mt_services.DeepLTranslator, answers([ok({})]), key="")
    with pytest.raises(TranslatorError):
        nokey.check()


def test_refused_proxy_is_not_retried():
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ConnectError("x", request=request) from ConnectionRefusedError()

    service = make(mt_services.GtxTranslator, handler)
    assert service.translate_window("你好") is None and service.translate_window("你好") is None
    assert len(calls) == 1


def test_chinese_variants_stay_local():
    service = make(mt_services.EdgeTranslator, answers([ok([])]), "zh", "zh-Hant")
    assert service.translate_window("汉语")[1] != "汉语"
    assert service.translate_batch(["汉语"])


def test_volc_unsupported_language_and_preconnect(monkeypatch):
    seen: list = []

    def handler(request):
        seen.append(1)
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(TranslatorError):
        make(mt_services.VolcTranslator, handler, target="xx").translate_batch(["你好"])

    class Inline:
        def __init__(self, target, **_kw):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(mt_services.threading, "Thread", Inline)
    service = make(mt_services.VolcTranslator, handler)
    service.preconnect()
    service.preconnect()                    # 刚握过：不重复
    assert seen


def test_bing_token_reuse_and_reset():
    page = 'IG:"ABC" params_AbusePreventionHelper = [123,"tok"] data-iid="translator.1"'
    pages = [httpx.Response(200, text=page)]
    posts: list = [ok([{"translations": [{"text": "訳"}]}])]

    def handler(request):
        if request.method == "GET":
            return pages[0]
        return posts[0]

    service = make(mt_services.BingTranslator, handler)
    service.deadline = time.monotonic() + 5
    assert service.translate_window("你好") == ("你好", "訳")
    assert service.translate_window("再见") == ("再见", "訳")
    service.deadline = None
    for bad in (ok([]), httpx.Response(429, text="x")):
        posts[0] = bad
        assert service.translate_window("你好") is None
        assert service._token is None
    pages[0] = httpx.Response(200, text="验证页")
    assert service.translate_window("你好") is None

    def down(request):
        raise httpx.ConnectError("down", request=request)

    service = make(mt_services.BingTranslator, down)
    assert service.translate_window("你好") is None
