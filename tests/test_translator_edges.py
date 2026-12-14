"""LLM 翻译器的出错、重试与解析兜底分支。"""

from __future__ import annotations

import json
import time

import httpx
import pytest
from test_translator_http import _ok, _translator

from lcsay import translator_llm
from lcsay.translator import LLMTranslator, TranslatorConfig, TranslatorError


def reply(content: str, finish: str = "stop", usage: dict | None = None) -> httpx.Response:
    return httpx.Response(200, json={
        "choices": [{"message": {"content": content}, "finish_reason": finish}],
        "usage": usage or {"total_tokens": 1}})


def test_key_placeholder_and_reasoning_tokens(monkeypatch):
    monkeypatch.delenv("LCSAY_NO_SUCH_KEY", raising=False)
    made = LLMTranslator(TranslatorConfig(api_key="", api_key_env="LCSAY_NO_SUCH_KEY"))
    assert made._auth == {"Authorization": "Bearer sk-lcsay"}
    assert made.last_reasoning_tokens is None
    made.last_usage = {"completion_tokens_details": {"reasoning_tokens": 7}}
    assert made.last_reasoning_tokens == 7
    made.close()
    made._http = None
    made.close()                                        # 关两次、关不掉都不报


def test_check_and_warmup():
    status = [200]

    def handler(request):
        if status[0] is None:
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(status[0], json={})

    tr = _translator(handler)
    assert tr.check()
    assert tr.warmup() >= 0
    for code in (401, 500):
        status[0] = code
        with pytest.raises(TranslatorError):
            tr.check()
    assert tr.warmup() == -1.0
    status[0] = None
    with pytest.raises(TranslatorError):
        tr.check()


def test_window_translation_paths():
    answers: list = []

    def handler(request):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    tr = _translator(handler, target_lang="ja", source_lang="zh")
    assert tr.translate_window("  ") is None
    answers[:] = [httpx.Response(500, text="boom")]
    assert tr.translate_window("你好") is None and tr.last_window_reason
    answers[:] = [reply("", "length"), reply("こんにちは")]
    assert tr.translate_window("你好")[1] == "こんにちは"
    answers[:] = [reply("")]
    assert tr.translate_window("你好") is None and tr.last_window_reason == "empty"
    answers[:] = [reply("あは" * 200), reply("あはは")]
    assert tr.translate_window("哈哈")[1] == "あはは" and tr.last_window_reason == "repeat"
    answers[:] = [reply("あは" * 200), httpx.Response(500, text="no")]
    assert len(tr.translate_window("哈哈")[1]) < 400
    for odd in ('{"a": "b", "c": "d"}', '["x","y"]', "안녕하세요", "你好吗朋友"):
        answers[:] = [reply(odd)]
        assert tr.translate_window("你好") is not None


@pytest.mark.parametrize("bili", [False, True])
def test_batch_retries_untranslated(monkeypatch, bili):
    tr = LLMTranslator(TranslatorConfig(api_key="k", target_lang="ja", source_lang="zh",
                                        bili_mode=bili))
    queue: list = []

    def fake_chat(_messages):
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(tr, "_chat", fake_chat)
    bad = json.dumps(["今天天气很好"], ensure_ascii=False)
    good = json.dumps(["今日はいい天気ですね"], ensure_ascii=False)
    assert tr.translate_batch(["", " "]) == []
    queue[:] = [bad, good]
    assert "今日" in tr.translate_batch(["今天天气很好"])[0][1]
    queue[:] = [bad, TranslatorError("x")]
    if bili:
        assert tr.translate_batch(["今天天气很好"])
        queue[:] = [bad, json.dumps([""])]
        assert tr.translate_batch(["今天天气很好"])
    else:
        with pytest.raises(TranslatorError):
            tr.translate_batch(["今天天气很好"])
        queue[:] = [json.dumps(["今天天气很好", "我们出去走走吧"], ensure_ascii=False), good]
        with pytest.raises(TranslatorError):
            tr.translate_batch(["今天天气很好", "我们出去走走吧"])


def test_parse_shapes_and_unwanted_params():
    parse = LLMTranslator._parse
    assert parse('[["原", "訳"]]', 1, ["a"]) == [("原", "訳")]
    assert parse('好的：["訳"] 以上', 1, ["a"]) == [("a", "訳")]
    parse("[不是 json]", 1, ["a"])
    parse('{"nothing": 1}', 1, ["a"])
    unwanted = LLMTranslator._unwanted
    assert unwanted("use max_completion_tokens", {"max_tokens": 1}, set()) == "max_tokens"
    assert unwanted("bad temperature", {"temperature": 1}, set()) == "temperature"
    assert unwanted("unknown field", {"reasoning_effort": "none"}, set()) == "reasoning_effort"
    assert unwanted("model not found", {"reasoning_effort": "none"}, set()) == ""
    adapted = LLMTranslator._adapt({"max_tokens": 5, "temperature": 0}, {"max_tokens"})
    assert adapted == {"max_completion_tokens": 5, "temperature": 0}


def test_hedged_request(monkeypatch):
    tr = LLMTranslator(TranslatorConfig(api_key="k", base_url="https://example.test/v1"))
    assert tr._hedged(lambda: 1) == 1
    tr.deadline = time.monotonic() - 1
    assert tr._hedged(lambda: 2) == 2
    calls: list = []

    def slow_first():
        calls.append(1)
        if len(calls) == 1:
            time.sleep(0.6)
        return len(calls)

    monkeypatch.setattr(translator_llm, "HEDGE_FRACTION", 0.05)
    tr.deadline = time.monotonic() + 2
    assert tr._hedged(slow_first) == 2                  # 补发的那个先回来

    def fails():
        raise ValueError("nope")

    tr.deadline = time.monotonic() + 2
    with pytest.raises(ValueError):
        tr._hedged(fails)
    tr.deadline = time.monotonic() + 0.1
    with pytest.raises(TranslatorError):
        tr._hedged(lambda: time.sleep(1.5))


def test_successful_reply_helper_still_works():
    tr = _translator(lambda _r: _ok("好"), target_lang="zh")
    assert tr._chat([{"role": "user", "content": "x"}]) == "好"
