"""12-12 反馈批次。"""

from __future__ import annotations

import time

import httpx

from lcsay import request_stats, romanize
from lcsay.chunking import build_messages, format_pair
from lcsay.edge_asr import EdgeStream
from lcsay.engine import Engine
from lcsay.settings import ENGINE_LOCAL, Settings
from lcsay.translator import LLMTranslator, TranslatorConfig
from lcsay.tts_route import mic_problem
from lcsay.vrchat_log import MicTail


def test_edge_stream_drops_connections_of_old_language():
    closed = []

    class Conn:
        def close(self):
            closed.append(True)

    language = ["ja-JP"]
    stream = EdgeStream("ja-JP", locale_of=lambda: language[0])
    stream._warm = Conn()
    stream._sync_locale()
    assert not closed
    language[0] = "en-US"
    stream._sync_locale()
    assert closed and stream.locale == "en-US" and stream._warm is None


def test_live_draft_waits_behind_unsent_sentences(monkeypatch):
    s = Settings(partial_translate=True, osc_enabled=False)
    engine = Engine(lambda: s)
    events = []
    monkeypatch.setattr(engine, "emit", lambda name, data=None: events.append(name))
    engine._partial_dst = "half"
    monkeypatch.setattr(engine._incr, "unsent", lambda: 1)
    engine.show_live_asr("还在说")
    assert "chatbox_live" not in events
    monkeypatch.setattr(engine._incr, "unsent", lambda: 0)
    engine.show_live_asr("还在说")
    assert "chatbox_live" in events


def test_translation_waits_for_local_model(monkeypatch):
    s = Settings(engine=ENGINE_LOCAL, mt_local_port=1)
    events = []
    engine = Engine(lambda: s, on_event=lambda name, data: events.append((name, data.get("state"))))
    done = []

    def slow_load():
        time.sleep(0.2)
        done.append(True)
        return {"ok": True}

    monkeypatch.setattr(engine, "load_local_model", slow_load)
    monkeypatch.setattr(engine, "get_translator", lambda *_a, **_k: list(done))
    engine.ensure_local_model()
    assert engine._ready_translator() == [True]
    assert [e for e in events if e[0] == "local_model"] == [
        ("local_model", "loading"), ("local_model", "ready")]


def test_endpoint_rejecting_parameters_is_retried_without_them():
    seen = []

    def handle(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content)
        seen.append(set(body))
        if "reasoning_effort" in body:
            return httpx.Response(400, text="Unrecognized request argument: reasoning_effort")
        if "max_tokens" in body:
            return httpx.Response(400, text="use max_completion_tokens instead")
        message = {"content": "<think>x</think>hi"}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    translator = LLMTranslator(TranslatorConfig(base_url="http://127.0.0.1:9/v1", bili_mode=False))
    translator._http = httpx.Client(transport=httpx.MockTransport(handle))
    assert translator.translate_window("你好") == ("你好", "hi")
    assert "max_completion_tokens" in seen[-1] and "reasoning_effort" not in seen[-1]
    seen.clear()
    translator.translate_window("再见")
    assert len(seen) == 1                       # 记住了，不再撞一次


def test_thinking_model_gets_more_room():
    limits = []

    def handle(request: httpx.Request) -> httpx.Response:
        import json

        limits.append(json.loads(request.content)["max_tokens"])
        if limits[-1] < 1000:
            return httpx.Response(200, json={"choices": [
                {"message": {"content": "<think>还在想"}, "finish_reason": "length"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "hi"}}]})

    translator = LLMTranslator(TranslatorConfig(base_url="http://127.0.0.1:9/v1", bili_mode=False))
    translator._http = httpx.Client(transport=httpx.MockTransport(handle))
    assert translator.translate_window("你好") == ("你好", "hi")
    assert len(limits) == 2


def test_source_annotation_in_bubble():
    s = Settings(source_lang="zh", target_lang="en", pinyin_source_enabled=True)
    spoken = romanize.for_spoken(s)
    assert spoken is not None
    text = build_messages([("Hello", "你好")], source_romanize=spoken)[0].text
    assert text == "Hello (你好)\nnǐhǎo"
    # 只发原话（不翻译）时也注
    assert build_messages([("你好", "你好")], source_romanize=spoken)[0].text == "你好\nnǐhǎo"
    # 气泡里不带原话就没有原话注音
    assert build_messages([("Hello", "你好")], show_source=False,
                          source_romanize=spoken)[0].text == "Hello"
    s.annotate_inline = True
    spoken = romanize.for_spoken(s)
    assert build_messages([("Hello", "你好")], source_romanize=spoken)[0].text == (
        "Hello (你好 [nǐhǎo])")


def test_source_annotation_pages_stay_within_limit():
    s = Settings(source_lang="zh", target_lang="en", pinyin_source_enabled=True)
    spoken = romanize.for_spoken(s)
    src = "今天晚上我们一起去那个很漂亮的地图看烟花吧，然后再去酒吧坐一会儿聊聊天。" * 2
    pages = build_messages([("Let us watch fireworks tonight. " * 4, src)],
                           source_romanize=spoken)
    assert len(pages) > 1 and all(len(p.text) <= 140 for p in pages)


def test_source_first_keeps_source_annotation_next_to_source():
    assert format_pair("Hello", "你好", roman="", source_first=True,
                       source_roman="nǐ hǎo") == "你好\nnǐ hǎo\n(Hello)"


def test_speaker_chinese_source_annotation():
    s = Settings(speaker_source_lang="zh", speaker_target_lang="en",
                 speaker_pinyin_source_enabled=True)
    assert romanize.for_source(s, "speaker", "你好") == "nǐhǎo"
    assert romanize.for_source(s, "mic", "你好") == ""


def test_mic_tail_follows_vrchat_log(tmp_path):
    log = tmp_path / "output_log_2026-12-12_00-00-00.txt"
    log.write_bytes(b"2026.12.12 00:00:01 Debug      -  uSpeak: SetInputDevice 0 (8 total) 'A'\r\n")
    tail = MicTail(tmp_path)
    assert tail.current() == "A"
    with log.open("ab") as handle:
        handle.write(b"2026.12.12 00:00:02 Debug      -  "
                     b"[Behaviour] Microphone device changing to 'CABLE Output (x)'\r\n")
    assert tail.current() == "CABLE Output (x)"
    assert tail.current(now=time.time() + 10_000) == ""       # VRChat 没在跑


def test_mic_problem_only_when_someone_would_hear_nothing():
    cable, real = "CABLE Output (x)", "Microphone (y)"
    assert mic_problem(Settings(tts_enabled=True), real) == "unheard"
    assert mic_problem(Settings(tts_enabled=True), cable) == ""
    assert mic_problem(Settings(), real) == ""                  # 没开朗读，用真麦克风很正常
    assert mic_problem(Settings(), cable) == "silent"           # 什么都没往里送
    assert mic_problem(Settings(mic_passthrough_always=True), cable) == ""
    assert mic_problem(Settings(tts_enabled=True, tts_output="ASIO"), real) == ""
    assert mic_problem(Settings(), "") == ""                    # VRChat 没在跑


def test_failures_without_a_status_are_split_into_connect_and_timeout():
    assert request_stats.failure(httpx.ConnectError("x")) == "connect"
    assert request_stats.failure(httpx.ConnectTimeout("x")) == "connect"
    assert request_stats.failure(httpx.ReadTimeout("x")) == "timeout"
    assert request_stats.failure(httpx.RemoteProtocolError("x")) == "connect"
    assert request_stats.failure(ValueError("x")) == "none"
