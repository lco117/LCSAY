from __future__ import annotations

from lcsay.translator import (
    LLMTranslator,
    MockTranslator,
    TranslatorConfig,
    _looks_like_json_blob,
    looks_untranslated,
)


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
    # 话没说完时模型常把提示词里包着原句的收尾引号抄出来
    assert LLMTranslator._clean_text_out("就像……”") == "就像……"
    assert LLMTranslator._clean_text_out("他说：“好的”") == "他说：“好的”"


def test_looks_untranslated_rules():
    assert looks_untranslated("你好", "你好", "en") is True
    assert looks_untranslated("你好", "Hello", "en") is False
    assert looks_untranslated("你好", "こんにちは", "ja") is False
    assert looks_untranslated("今日は", "今日は", "en", source_lang="ja") is False


def test_json_blob_sentinel():
    assert _looks_like_json_blob('[["a","b"]]') is True
    assert _looks_like_json_blob("こんにちは") is False


def _bare_translator(monkeypatch, reply: str, bili: bool = True,
                     target: str = "ja") -> LLMTranslator:
    cfg = TranslatorConfig(bili_mode=bili, target_lang=target, api_key="x")
    tr = LLMTranslator(cfg)
    monkeypatch.setattr(tr, "_raw_chat", lambda system, payload, raw_user=False: reply)

    def fake_request(sentences, strict=False):
        return [(s, reply) for s in sentences]

    monkeypatch.setattr(tr, "_request", fake_request)
    return tr


def test_translate_window_accepts_clean_reply(monkeypatch):
    tr = _bare_translator(monkeypatch, "今日はいい天気ですね")
    got = tr.translate_window("今天天气不错")
    assert got == ("今天天气不错", "今日はいい天気ですね")
    assert tr.last_window_reason == ""


def test_translate_window_keeps_echo_but_flags(monkeypatch):
    """乐观输出：提示词回显只打标签，译文照样返回（不再整句丢弃）。"""
    reply = "你的任务是翻译这句话"
    tr = _bare_translator(monkeypatch, reply)
    assert tr.translate_window("今天天气不错") == ("今天天气不错", reply)
    assert tr.last_window_reason == "leak"


def test_translate_window_keeps_wrong_script_but_flags(monkeypatch):
    """跑到别的语言也照发，只记 wrong_script。"""
    reply = "The weather is nice today"
    tr = _bare_translator(monkeypatch, reply)
    assert tr.translate_window("今天天气不错") == ("今天天气不错", reply)
    assert tr.last_window_reason == "wrong_script"


def test_translate_window_long_translation_is_published(monkeypatch):
    """长句回归：中→西里正常译文会到源句 4 倍长度，旧版判回声整句吞掉。

    「这句话的意思是：如果我落下一滴眼泪，能否换来一点同情？」27 字 → 103 字符，
    旧阈值 max(40, 27*3+20)=101 差 2 个字符，直接丢。这条钉死它必须发出来。
    """
    src = "这句话的意思是：如果我落下一滴眼泪，能否换来一点同情？"
    reply = ("El significado de esta frase es: si derramo una lágrima, "
             "¿podría obtener a cambio un poco de compasión?")
    tr = _bare_translator(monkeypatch, reply, target="es")
    got = tr.translate_window(src)
    assert got == (src, reply)
    assert tr.last_window_reason == ""     # 5.5 倍膨胀率下它不算异常
    assert len(reply) > max(40, len(src) * 3 + 20)   # 确实超过了旧阈值


def test_translate_window_empty_reply_still_fails(monkeypatch):
    tr = _bare_translator(monkeypatch, "   ")
    assert tr.translate_window("今天天气不错") is None
    assert tr.last_window_reason == "empty"


def test_translate_batch_bili_mode_rewrites_source(monkeypatch):
    tr = _bare_translator(monkeypatch, "今日はいい天気")
    pairs = tr.translate_batch(["今天天气不错"])
    assert pairs == [("今天天气不错", "今日はいい天気")]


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
    assert mock.translate_window("你好") == ("你好", "[EN] 你好")
    assert mock.warmup() == 0.0


# ---------------------------------------------------------------- 后端注册表
def test_builtin_backends_are_registered_and_satisfy_protocol():
    from lcsay import translator as tm

    assert {"index", "openai", "local"} <= set(tm.backend_names())
    # local 需要本机服务，不进 CLI
    assert tm.cli_backend_names() == ["index", "openai", "deepl", "google", "microsoft", "edge",
                                      "volc", "gtx", "bing"]
    assert isinstance(tm.MockTranslator(), tm.Translator)
    assert isinstance(tm.LLMTranslator(tm.TranslatorConfig()), tm.Translator)


def test_registered_backend_is_selected_by_engine_name_and_shows_up_everywhere():
    from lcsay import cli
    from lcsay import translator as tm
    from lcsay.settings import ENGINE_PRESETS, Settings
    from lcsay.ui_common import ENGINE_VALUES

    built = []

    def factory(settings):
        built.append(settings.engine)
        return tm.MockTranslator()

    preset = {"label": "假后端（测试）", "base_url": "http://x/v1", "model": "m",
              "api_key": "k", "user_agent": ""}
    tm.register_backend("fakeback", factory, preset=preset)
    try:
        settings = Settings()
        settings.apply_engine_preset("fakeback")                    # 预置切换认得它
        assert settings.engine == "fakeback" and settings.base_url == "http://x/v1"
        settings.normalize()
        assert settings.engine == "fakeback"                        # 不会被当成非法值踢回 index
        assert isinstance(tm.build_translator(settings), tm.MockTranslator)
        assert built == ["fakeback"]
        assert ENGINE_VALUES["假后端（测试）"] == "fakeback"          # 界面下拉框的映射
        assert "fakeback" in cli.build_parser().parse_args(["--engine", "fakeback"]).engine
    finally:
        tm.unregister_backend("fakeback")
    assert "fakeback" not in ENGINE_PRESETS and "fakeback" not in tm.backend_names()


def test_unknown_engine_falls_back_to_index_backend():
    from lcsay import translator as tm
    from lcsay.settings import Settings

    settings = Settings()
    settings.engine = "uninstalled-backend"
    assert isinstance(tm.build_translator(settings), tm.LLMTranslator)


def test_register_backend_rejects_bad_names():
    import pytest

    from lcsay import translator as tm

    with pytest.raises(ValueError):
        tm.register_backend("bad name", lambda s: tm.MockTranslator())
