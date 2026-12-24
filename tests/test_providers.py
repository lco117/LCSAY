"""OpenAI 兼容接口的服务商：各家分开存、关思考、报错；微软翻译官方版。"""

from __future__ import annotations

import json

import httpx
import pytest

from lcsay import i18n, providers
from lcsay.diagnostics import redact_settings
from lcsay.mt_services import MicrosoftTranslator, build_service
from lcsay.settings import (
    ENGINE_MICROSOFT,
    ENGINE_OPENAI,
    SECRET_FIELDS,
    Settings,
)
from lcsay.translator import LLMTranslator, TranslatorConfig, TranslatorError

KEY = "secret-key-123"


@pytest.fixture(autouse=True)
def _chinese():
    previous = i18n.current_language()
    i18n.set_language("zh")
    yield
    i18n.set_language(previous)


def _llm(handler, base_url, model="m"):
    tr = LLMTranslator(TranslatorConfig(base_url=base_url, model=model, api_key=KEY,
                                        source_lang="zh", target_lang="ja"))
    tr._http = httpx.Client(transport=httpx.MockTransport(handler))
    return tr


def _ok(text="おはよう", **usage):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}], "usage": usage})


# ---------------------------------------------------------------- 分开存
def test_each_provider_keeps_its_own_key_and_model():
    s = Settings(engine=ENGINE_OPENAI, base_url="https://my.example/v1", model="mine",
                 api_key="k0", openai_provider="custom")
    providers.remember(s, "chat")
    assert not providers.recall(s, "chat", "deepseek")          # 没填过：用预设
    assert (s.base_url, s.model, s.api_key) == ("https://api.deepseek.com", "deepseek-flash", "")
    s.api_key = "k1"
    providers.remember(s, "chat")
    assert providers.recall(s, "chat", "custom")
    assert (s.base_url, s.model, s.api_key) == ("https://my.example/v1", "mine", "k0")
    providers.recall(s, "chat", "deepseek")
    assert s.api_key == "k1"


def test_saved_keys_are_encrypted_and_hidden_from_diagnostics():
    s = Settings(engine=ENGINE_OPENAI, api_key=KEY)
    providers.remember(s, "chat")
    s.asr_api_key = KEY
    providers.remember(s, "speech")
    assert {"openai_profiles", "asr_api_profiles", "ali_asr_key", "asr_api_key",
            "microsoft_api_key"} <= set(SECRET_FIELDS)
    assert KEY not in json.dumps(redact_settings(s.to_dict()), ensure_ascii=False)


@pytest.mark.parametrize("raw", ["", "{坏", "[]", '{"a": 1}'])
def test_broken_profiles_are_ignored(raw):
    assert providers.profiles(raw) == {}


def test_an_old_config_is_recognised_by_its_address():
    s = Settings.from_dict({"engine": ENGINE_OPENAI, "base_url": "https://api.groq.com/openai/v1"})
    assert s.openai_provider == "groq"
    s = Settings.from_dict({"engine": ENGINE_OPENAI, "base_url": "https://my.example/v1"})
    assert s.openai_provider == "custom"
    assert Settings.from_dict({"openai_provider": "没有这家"}).openai_provider == "custom"


# ---------------------------------------------------------------- 关思考
@pytest.mark.parametrize(("url", "model", "expected"), [
    ("https://api.deepseek.com", "deepseek-flash", {"thinking": {"type": "disabled"}}),
    ("https://open.bigmodel.cn/api/paas/v4", "glm", {"thinking": {"type": "disabled"}}),
    ("https://dashscope.aliyuncs.com/compatible-mode/v1", "q", {"enable_thinking": False}),
    ("https://api.siliconflow.cn/v1", "q", {"enable_thinking": False}),
    ("https://openrouter.ai/api/v1", "q", {"reasoning": {"effort": "none"}}),
    ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.5-flash",
     {"reasoning_effort": "none"}),
    ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-3.5-flash-lite",
     {"reasoning_effort": "minimal"}),
    ("https://my.example/v1", "m", {"reasoning_effort": "none"}),
])
def test_each_provider_turns_thinking_off_its_own_way(url, model, expected):
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return _ok()

    _llm(handler, url, model).try_out()
    sent = {k: v for k, v in bodies[0].items()
            if k in ("thinking", "enable_thinking", "reasoning", "reasoning_effort")}
    assert sent == expected


def test_refused_thinking_switch_steps_down_and_is_remembered():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        if bodies[-1].get("reasoning_effort") == "none":
            return httpx.Response(400, json={"error": {"message": "reasoning_effort none"}})
        return _ok()

    tr = _llm(handler, "https://api.openai.com/v1")
    tr.try_out()
    tr.try_out()
    assert [b.get("reasoning_effort") for b in bodies] == ["none", "low", "low"]


def test_another_refused_parameter_does_not_turn_thinking_back_on():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        if "max_tokens" in bodies[-1]:
            return httpx.Response(400, json={"error": {"message":
                "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead."}})
        return _ok()

    _llm(handler, "https://api.openai.com/v1").try_out()
    assert "max_completion_tokens" in bodies[-1]
    assert all(b["reasoning_effort"] == "none" for b in bodies)


# ---------------------------------------------------------------- 测试按钮、模型列表
@pytest.mark.parametrize(("status", "message", "expected"), [
    (401, "bad key", "密钥不对"), (402, "Insufficient Balance", "余额"),
    (404, "no model", "模型名"), (429, "slow down", "频繁"), (400, "Arrearage", "余额")])
def test_test_button_says_what_is_wrong(status, message, expected):
    tr = _llm(lambda _r: httpx.Response(status, json={"error": {"message": message}}),
              "https://api.deepseek.com")
    with pytest.raises(TranslatorError, match=expected):
        tr.try_out()


def test_test_button_warns_about_thinking_models():
    tr = _llm(lambda _r: _ok(completion_tokens_details={"reasoning_tokens": 50}),
              "https://my.example/v1")
    assert "思考" in tr.try_out()


def test_model_list(monkeypatch):
    from lcsay import translator_net

    def client(handler):
        monkeypatch.setattr(translator_net, "_http_client", lambda *_a, **_k: httpx.Client(
            transport=httpx.MockTransport(handler)))

    client(lambda _r: httpx.Response(200, json={"data": [
        {"id": "models/b"}, {"id": "a"}, {"id": "a"}, {}]}))
    assert providers.model_ids("https://x.example/v1", KEY) == ["a", "b"]
    client(lambda _r: httpx.Response(401, json=[{"error": {"message": KEY}}]))
    with pytest.raises(RuntimeError, match="密钥不对"):
        providers.model_ids("https://x.example/v1", KEY)


# ---------------------------------------------------------------- 微软官方
def _microsoft(handler, region="East Asia"):
    service = MicrosoftTranslator(KEY, "zh", "zh-Hant", region=region)
    service._http.close()
    service._http = httpx.Client(transport=httpx.MockTransport(handler))
    return service


def test_microsoft_request_shape():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=[{"translations": [{"text": "Hello", "to": "en"}]}])

    service = _microsoft(handler)
    service.target_lang = "en"
    assert service.translate_window("你好") == ("你好", "Hello")
    request = seen[0]
    assert request.url.host == "api.cognitive.microsofttranslator.com"
    assert dict(request.url.params) == {"api-version": "3.0", "to": "en"}
    assert request.headers["Ocp-Apim-Subscription-Key"] == KEY
    assert request.headers["Ocp-Apim-Subscription-Region"] == "eastasia"
    assert json.loads(request.content) == [{"Text": "你好"}]
    _microsoft(handler, region="").check()
    assert "Ocp-Apim-Subscription-Region" not in seen[-1].headers


def test_microsoft_errors_and_factory():
    service = _microsoft(lambda _r: httpx.Response(401, json={"error": {"code": 401000,
                                                                        "message": KEY}}))
    with pytest.raises(TranslatorError, match="区域") as caught:
        service.check()
    assert KEY not in str(caught.value)
    built = build_service(Settings(engine=ENGINE_MICROSOFT, microsoft_api_key=KEY,
                                   microsoft_region="eastasia"))
    assert isinstance(built, MicrosoftTranslator) and built.region == "eastasia"
