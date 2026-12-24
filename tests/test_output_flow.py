"""翻译与输出：单句时限、失败提示、会话粘贴、通道互不拖累、超长分页、typing 提示。"""

from __future__ import annotations

import time
from types import SimpleNamespace

from conftest import FakeTranslator

from lcsay.chunking import align_split, build_messages
from lcsay.engine import Engine
from lcsay.incr import IncrementalTranslator
from lcsay.settings import Settings
from lcsay.translator import LLMTranslator, TranslatorConfig, TranslatorError


def _wait(condition, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return bool(condition())


def _cfg(**kw) -> SimpleNamespace:
    base = {"concurrency": 2, "batch_sentences": 1,
            "merge_below_chars": 0, "chunk_limit": 140, "page_max": 10,
            "page_hold_s": 0.0, "show_source": False, "separator": "nl",
            "min_interval_s": 0.0, "timeout_s": 12.0}
    return SimpleNamespace(**{**base, **kw})


def _settings(**kw) -> Settings:
    settings = Settings(**kw)
    settings.osc_enabled = False
    return settings


# ---------------------------------------------------------------- 单句时限
class SlowFail(FakeTranslator):
    def translate_window(self, sentence):
        self.calls.append(sentence)
        if sentence == "超时的一句":
            time.sleep(0.4)
            return None
        return (sentence, "ok")


def test_no_second_attempt_once_the_deadline_has_passed():
    translator = SlowFail()
    incr = IncrementalTranslator(lambda *_a: translator, lambda: _cfg(timeout_s=0.3,
                                                                      concurrency=1))
    incr.begin()
    incr.feed("前一句")
    incr.feed("超时的一句")
    assert incr.end(wait_s=3.0)["pending"] == 0
    assert translator.calls.count("超时的一句") == 1


def test_request_timeout_never_exceeds_what_is_left_of_the_deadline(monkeypatch):
    translator = LLMTranslator(TranslatorConfig(base_url="http://127.0.0.1:1/v1", timeout=12))
    seen: list[float] = []

    def post(url, **kw):
        seen.append(max(kw["timeout"].as_dict().values()))        # 连接、收、发各有各的时限
        raise TranslatorError("stop")

    monkeypatch.setattr(translator._http, "post", post)
    translator.deadline = time.monotonic() + 2.0
    assert translator.translate_window("你好") is None
    assert seen and seen[0] <= 2.0
    translator.deadline = time.monotonic() - 1.0
    assert translator.translate_window("你好") is None
    assert len(seen) == 1                               # 时限已过：请求都不发
    translator.close()


# ---------------------------------------------------------------- 麦克风翻译失败要说一声
def test_mic_translation_failure_is_reported_but_not_flooded():
    events: list[str] = []
    engine = Engine(lambda: _settings(), on_event=lambda n, _p: events.append(n))
    for _ in range(5):
        engine._on_translate_failed("句子", {}, "mic")
    assert events.count("error") == 1


# ---------------------------------------------------------------- 会话粘贴
def test_session_paste_has_only_my_words_and_waits_for_the_queue(monkeypatch):
    settings = _settings(clipboard_auto_paste=True, clipboard_paste_when="session",
                         mode="ptt", live_caption=False)
    engine = Engine(lambda: settings)
    pasted: list[str] = []
    monkeypatch.setattr("lcsay.engine.publish.paste_text",
                        lambda text, **_kw: pasted.append(text) or True)
    monkeypatch.setattr(engine.stats, "save", lambda: None)
    monkeypatch.setattr(engine._history, "append", lambda *_a: None)
    translator = FakeTranslator(delay=0.5)
    engine._incr._translator_factory = lambda *_a: translator
    settings.timeout_s = 2.0
    engine._incr.begin()
    engine._incr.feed("别人说的", channel="speaker")
    engine._incr.feed("我说的")
    monkeypatch.setattr(engine._incr, "end",
                        lambda wait_s=0.0, _end=engine._incr.end: _end(wait_s=0.0))
    engine._finish(["已定稿"])
    assert _wait(lambda: pasted)
    assert pasted == ["JA:我说的"]


# ---------------------------------------------------------------- 扬声器不等气泡节流
def test_window_channels_do_not_wait_for_chatbox_pacing():
    sent: list[tuple[float, str]] = []

    def send(text, gap, channel="mic", **_kw):
        if channel == "mic":
            time.sleep(1.0)                              # 气泡节流
        sent.append((time.time(), channel))

    incr = IncrementalTranslator(lambda *_a: FakeTranslator(), lambda: _cfg(), send=send)
    incr.begin()
    incr.feed("我的话")
    time.sleep(0.2)
    start = time.time()
    incr.feed("别人的话", channel="speaker")
    assert _wait(lambda: any(c == "speaker" for _t, c in sent))
    assert next(t for t, c in sent if c == "speaker") - start < 0.5
    incr.end(wait_s=3.0)


def test_idle_callback_fires_once_my_queue_is_empty():
    idle: list[int] = []
    published: list[str] = []
    incr = IncrementalTranslator(lambda *_a: FakeTranslator(delay=0.1), lambda: _cfg(),
                                 on_published=lambda d, _s, _m: published.append(d),
                                 on_idle=lambda: idle.append(len(published)))
    incr.begin()
    incr.feed("一")
    assert _wait(lambda: idle == [1]), idle
    incr.end(wait_s=1.0)


def test_typing_indicator_goes_out_when_queue_drains(monkeypatch):
    settings = Settings(mode="ptt")
    engine = Engine(lambda: settings)
    states: list[bool] = []
    monkeypatch.setattr(engine, "_sender",
                        lambda _s: SimpleNamespace(typing=states.append))
    engine._typing(True)
    engine._incr.on_idle()
    assert states == [True, False]


# ---------------------------------------------------------------- 超长一句不丢字
def test_very_long_pair_keeps_paging_instead_of_truncating():
    source = "今天天气很好我们一起出去走走吧" * 30
    translated = "word " * 400
    for show in (True, False):
        pages = align_split(translated, source, 140, show)
        assert "".join(t for t, _s in pages).replace(" ", "") == translated.replace(" ", "")
        assert "".join(s for _t, s in pages) == source
        messages = build_messages([(translated, source)], limit=140, show_source=show)
        assert all(len(m.text) <= 140 for m in messages)
        text = "".join(m.text for m in messages)
        assert text.count("word") == 400
        if show:
            assert sum(text.count(c) for c in "今") == 30
