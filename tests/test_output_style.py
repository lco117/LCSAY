"""译文输出风格：提示词多一行、原文不动、只作用于麦克风通道。"""

from __future__ import annotations

import pytest

from lcsay.cache import TranslationCache
from lcsay.incr import IncrementalTranslator
from lcsay.settings import ENGINE_DEEPL, ENGINE_INDEX, ENGINE_OPENAI, Settings
from lcsay.styles import STYLE_LABELS, parse_custom, style_line
from lcsay.translator import (
    SENTENCE_SYSTEM,
    SYSTEM_PROMPT,
    LLMTranslator,
    TranslatorConfig,
    build_translator,
)


def _recording(monkeypatch, reply: str, **cfg):
    translator = LLMTranslator(TranslatorConfig(api_key="x", bili_mode=False, **cfg))
    systems: list[str] = []

    def chat(messages):
        systems.append(messages[0]["content"])
        return reply

    monkeypatch.setattr(translator, "_chat", chat)
    return translator, systems


def test_every_preset_but_plain_adds_a_line():
    for style in STYLE_LABELS:
        assert bool(style_line(style)) is bool(style)
    assert style_line("nonsense") == ""


def test_style_applies_to_llm_engines_only():
    s = Settings(output_style="catgirl")
    for engine, expected in ((ENGINE_OPENAI, style_line("catgirl")),
                             (ENGINE_INDEX, style_line("catgirl"))):
        s.apply_engine_preset(engine)
        assert s.active_style == expected
        translator = build_translator(s)
        assert translator.cfg.style == expected
        translator.close()
    s.apply_engine_preset(ENGINE_DEEPL)
    assert s.active_style == ""
    assert s.output_style == "catgirl"          # 换引擎不丢选择


def test_custom_style_is_one_prompt_line():
    s = Settings.from_dict({"custom_styles": "古风=用文言腔调翻译\n坏行\n名=",
                            "output_style": "custom:古风"})
    assert parse_custom(s.custom_styles) == {"古风": "用文言腔调翻译"}
    assert s.active_style == "译文风格：用文言腔调翻译"
    gone = Settings.from_dict({"output_style": "custom:古风"})
    assert gone.output_style == ""


def test_unknown_style_in_config_falls_back_to_plain():
    assert Settings.from_dict({"output_style": "gone"}).output_style == ""
    assert Settings.from_dict({"output_style": "tsundere"}).output_style == "tsundere"


def test_plain_prompts_are_unchanged(monkeypatch):
    translator, systems = _recording(monkeypatch, "こんにちは")
    translator.translate_window("你好")
    translator.translate_batch(["你好"])
    assert systems[0] == SENTENCE_SYSTEM
    assert systems[1] == SYSTEM_PROMPT.replace("{source}", "Chinese").replace(
        "{target}", "Japanese")


def test_styled_prompts_keep_recognized_source(monkeypatch):
    reply = '[{"src":"你好喵","dst":"こんにちはにゃ"}]'
    translator, systems = _recording(monkeypatch, reply, style=style_line("catgirl"))
    assert translator.translate_batch(["你好"]) == [("你好", "こんにちはにゃ")]
    assert translator.translate_window("你好")[0] == "你好"
    assert all(system.endswith("\n" + style_line("catgirl")) for system in systems)


def test_same_language_rewrite_asks_the_model(monkeypatch):
    translator, systems = _recording(
        monkeypatch, "你今天真好看喵", style=style_line("catgirl"),
        source_lang="zh", target_lang="zh-Hant")
    translator.translate_window("你真好看")
    assert systems


@pytest.mark.parametrize("channel", ["speaker", "ocr"])
@pytest.mark.parametrize("target", ["", "zh"])      # 空 = 方向和麦克风一样
def test_other_channels_never_get_the_style(channel, target):
    s = Settings(output_style="tactful", speaker_target_lang=target or "ja",
                 ocr_target_lang=target or "ja", speaker_source_lang="zh",
                 ocr_source_lang="zh")
    s.apply_engine_preset(ENGINE_OPENAI)
    incr = IncrementalTranslator(translator_factory=lambda *_: None, config_provider=lambda: s)
    assert incr._variant_for("mic") is None
    assert incr._variant_for(channel).active_style == ""
    assert s.output_style == "tactful"


def test_cache_separates_styles():
    cache = TranslationCache()
    cache.put("你好", "ja", "こんにちは")
    assert cache.get("你好", "ja", "catgirl") is None
    cache.put("你好", "ja", "こんにちはにゃ", "catgirl")
    assert cache.get("你好", "ja") == "こんにちは"
    assert cache.get("你好", "ja", "catgirl") == "こんにちはにゃ"


def test_original_only_sends_what_was_said():
    """只发原文：不调用翻译、气泡里不排成「A (A)」，别的通道照常。"""
    from lcsay.chunking import build_messages, format_pair
    from lcsay.settings import Settings

    assert format_pair("你好", "你好。") == "你好"
    assert [m.text for m in build_messages([("你好", "你好")])] == ["你好"]
    s = Settings(translate_enabled=False, second_lang_enabled=True, source_lang="zh",
                 target_lang="ja")
    assert s.second_target == "" and s.speech_lang == "zh"
