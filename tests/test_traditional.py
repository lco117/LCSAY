"""繁体中文：识别结果按通道转台湾正体，译文向模型要简体、回来再转。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from lcsay import zhconv
from lcsay.engine import CaptionService, Engine
from lcsay.incr import IncrementalTranslator
from lcsay.settings import BUILTIN_LANG_LABELS, LANG_NAMES, Settings
from lcsay.translator import LLMTranslator, TranslatorConfig, looks_untranslated


def test_converts_to_taiwan_wording_and_back():
    assert zhconv.to_traditional("鼠标和软件") == "滑鼠和軟體"
    assert zhconv.to_simplified("滑鼠和軟體") == "滑鼠和软体"
    assert zhconv.base_lang("zh-Hant") == "zh" and zhconv.base_lang("ja") == "ja"


@pytest.mark.parametrize("text,source,expected", [
    ("这里的软件", "zh-Hant", "這裡的軟體"),
    ("这里的软件", "zh", "这里的软件"),
    ("这里的软件", "auto", "这里的软件"),
    ("学校に行きます", "zh-Hant", "学校に行きます"),       # 日语汉字不能动
    ("학교 学校", "zh-Hant", "학교 学校"),
])
def test_recognized_text_follows_the_channel_language(text, source, expected):
    assert zhconv.for_recognized(text, source) == expected


def test_setting_is_a_builtin_language():
    assert BUILTIN_LANG_LABELS["zh-Hant"] == "繁体中文" and "zh-Hant" in LANG_NAMES
    s = Settings.from_dict({"source_lang": "zh-Hant", "target_lang": "zh-Hant"})
    assert (s.source_lang, s.target_lang) == ("zh-Hant", "zh-Hant")


def _engine(**kw):
    settings = Settings(**kw)
    settings.osc_enabled = False
    engine = Engine(lambda: settings)
    fed: list[tuple[str, str]] = []
    engine.feed_sentence = lambda text, stt_ms=None, channel="mic", meta=None: fed.append(
        (channel, text))
    return engine, fed


def test_each_channel_converts_by_its_own_source_language():
    engine, fed = _engine(source_lang="zh-Hant", speaker_source_lang="auto")
    caption = CaptionService(engine)
    caption._on_final("这里的软件")
    engine._on_speaker_final("这里的软件")
    engine._on_asr_result("speaker", None, SimpleNamespace(text="软件", infer_seconds=0,
                                                           audio_seconds=1))
    engine._on_asr_result("mic", None, SimpleNamespace(text="软件", infer_seconds=0,
                                                       audio_seconds=1))
    assert fed == [("mic", "這裡的軟體"), ("speaker", "这里的软件"), ("speaker", "软件"),
                   ("mic", "軟體")]
    assert caption.finals == ["這裡的軟體"]


def test_screen_text_converts_when_its_source_is_traditional():
    engine, fed = _engine(ocr_source_lang="zh-Hant")
    engine._on_ocr_text("软件")
    assert fed == [("ocr", "軟體")]


def _translator(source: str, target: str, reply: str = "这个软件"):
    translator = LLMTranslator(TranslatorConfig(base_url="http://127.0.0.1:1/v1",
                                                source_lang=source, target_lang=target))
    asked: list[str] = []

    def chat(messages):
        asked.append(" ".join(m["content"] for m in messages))
        return reply

    translator._chat = chat
    return translator, asked


def test_model_is_asked_for_simplified_and_result_converted():
    translator, asked = _translator("ja", "zh-Hant")
    assert translator.translate_window("このソフト") == ("このソフト", "這個軟體")
    assert "Traditional" not in asked[0] and "Chinese" in asked[0]


@pytest.mark.parametrize("source,target,text,expected", [
    ("zh", "zh-Hant", "这个软件", "這個軟體"),
    ("zh-Hant", "zh", "這個軟體", "这个软体"),
    ("zh-Hant", "zh-Hant", "这个软件", "這個軟體"),
])
def test_between_the_two_scripts_no_request_is_made(source, target, text, expected):
    translator, asked = _translator(source, target)
    assert translator.translate_window(text) == (text, expected)
    assert translator.translate_batch([text]) == [(text, expected)]
    assert asked == []


def test_kana_is_still_translated_between_chinese_settings():
    translator, asked = _translator("zh", "zh-Hant")
    translator.translate_window("こんにちは")
    assert asked


def test_traditional_source_is_judged_like_chinese():
    assert looks_untranslated("這是一句話", "這是一句話呀", "en", "zh-Hant") is True
    assert looks_untranslated("這是一句話", "这是一句话", "zh", "zh-Hant") is False


def test_auto_speaker_source_is_not_mistaken_for_my_language():
    cfg = SimpleNamespace(source_lang="zh", target_lang="zh-Hant",
                          speaker_source_lang="auto", speaker_target_lang="zh-Hant")
    incr = IncrementalTranslator(lambda *_a: None, lambda: cfg)
    variant = incr._variant_for("speaker")
    assert variant is not None and variant.source_lang == "auto"


def test_screen_text_auto_source_stays_auto_for_llm_engines():
    """屏幕上可能是任何语言：大模型引擎下也不能把 `auto` 退回成我的源语言。"""
    cfg = SimpleNamespace(source_lang="zh", target_lang="en", engine="openai",
                          ocr_source_lang="auto", ocr_target_lang="ja")
    incr = IncrementalTranslator(lambda *_a: None, lambda: cfg)
    variant = incr._variant_for("ocr")
    assert variant is not None
    assert variant.source_lang == "auto" and variant.target_lang == "ja"
