from __future__ import annotations

import pytest

from lcsay.translator import (LLMTranslator, MockTranslator, TranslatorConfig,
                                TranslatorError, _looks_like_json_blob, looks_untranslated)


def test_parse_object_array_keeps_fixed_source():
    pairs = LLMTranslator._parse('[{"src":"你好","dst":"こんにちは"}]', 1, ["你好"])
    assert pairs == [("你好", "こんにちは")]


def test_parse_string_array_falls_back_to_input():
    pairs = LLMTranslator._parse('["a","b"]', 2, ["x", "y"])
    assert pairs == [("x", "a"), ("y", "b")]


def test_parse_pads_missing_items():
    pairs = LLMTranslator._parse('["only"]', 3, ["x", "y", "z"])
    assert len(pairs) == 3
    assert pairs[1] == ("y", "")


def test_parse_code_fence_and_prose_lines():
    assert LLMTranslator._parse('```json\n["译文"]\n```', 1, ["原文"])[0][1] == "译文"
    pairs = LLMTranslator._parse("第一行\n第二行", 2, ["a", "b"])
    assert [p[1] for p in pairs] == ["第一行", "第二行"]


def test_parse_unwraps_sentences_key():
    content = '{"sentences":["x","y"]}'
    assert [p[1] for p in LLMTranslator._parse(content, 2, ["a", "b"])] == ["x", "y"]


def test_clean_text_out_strips_wrappers():
    assert LLMTranslator._clean_text_out("译文：こんにちは") == "こんにちは"
    assert LLMTranslator._clean_text_out("「テスト」") == "テスト"


def test_looks_untranslated_rules():
    assert looks_untranslated("你好", "你好", "en") is True
    assert looks_untranslated("你好", "Hello", "en") is False
    assert looks_untranslated("你好", "こんにちは", "ja") is False
    assert looks_untranslated("今日は", "今日は", "en", source_lang="ja") is False


def test_json_blob_sentinel():
    assert _looks_like_json_blob('[["a","b"]]') is True
    assert _looks_like_json_blob("こんにちは") is False


def _bare_translator(monkeypatch, reply: str, bili: bool = True) -> LLMTranslator:
    cfg = TranslatorConfig(bili_mode=bili, target_lang="ja", api_key="x")
    tr = LLMTranslator(cfg)
    monkeypatch.setattr(tr, "_raw_chat", lambda system, payload, raw_user=False: reply)

    def fake_request(sentences, strict=False):
        return [(s, reply) for s in sentences]

    monkeypatch.setattr(tr, "_request", fake_request)
    return tr


def test_translate_window_accepts_clean_reply(monkeypatch):
    tr = _bare_translator(monkeypatch, "今日はいい天気ですね")
    got = tr.translate_window(["昨日は雨だった"], "今天天气不错")
    assert got == ("今天天气不错", "今日はいい天気ですね")
    assert tr.last_window_reason == ""


def test_translate_window_rejects_echo(monkeypatch):
    tr = _bare_translator(monkeypatch, "上一句是“昨日は雨だった”，所以")
    assert tr.translate_window(["昨日は雨だった"], "今天天气不错") is None
    assert tr.last_window_reason == "echo"


def test_translate_window_rejects_wrong_script(monkeypatch):
    tr = _bare_translator(monkeypatch, "The weather is nice today")
    assert tr.translate_window([], "今天天气不错") is None
    assert tr.last_window_reason == "bad"


def test_translate_batch_bili_mode_rewrites_source(monkeypatch):
    tr = _bare_translator(monkeypatch, "今日はいい天気")
    pairs = tr.translate_batch(["今天天气不错"])
    assert pairs == [("今天天气不错", "今日はいい天気")]
    assert tr.cfg._history[-1] == "今天天气不错"


def test_translate_batch_retries_single_bad_sentence(monkeypatch):
    cfg = TranslatorConfig(bili_mode=True, target_lang="ja", api_key="x")
    tr = LLMTranslator(cfg)
    calls: list[list[str]] = []

    def fake_request(sentences, strict=False):
        calls.append(list(sentences))
        if len(sentences) > 1:
            return [(sentences[0], "今日はいい天気"), (sentences[1], sentences[1])]
        return [(sentences[0], "元気ですか")]

    monkeypatch.setattr(tr, "_request", fake_request)
    pairs = tr.translate_batch(["今天天气不错", "你好吗"])
    assert pairs[0][1] == "今日はいい天気"
    assert pairs[1][1] == "元気ですか"
    assert len(calls) == 2


def test_mock_translator_interface():
    mock = MockTranslator(TranslatorConfig(target_lang="en"))
    assert mock.translate_window([], "你好") == ("你好", "[EN] 你好")
    assert mock.warmup() == 0.0
