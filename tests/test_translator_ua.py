"""翻译请求带自己的 User-Agent；用户在配置里写了就用用户的。"""

from __future__ import annotations

from lcsay import __version__
from lcsay.translator import LLMTranslator, TranslatorConfig, _http_client


def test_requests_identify_themselves():
    client = _http_client("https://example.com/v1", 5)
    assert client.headers["User-Agent"] == f"LCSAY/{__version__}"
    client.close()


def test_a_configured_user_agent_wins():
    translator = LLMTranslator(TranslatorConfig(user_agent="mine/1"))
    assert translator._http.headers["User-Agent"] == "mine/1"
    translator._http.close()
