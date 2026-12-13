"""端点变慢时补发请求、复读检测、翻不出来时改发原文。"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import httpx

from lcsay.incr import IncrementalTranslator
from lcsay.repetition import collapse, is_degenerate, squeeze_stutter
from lcsay.translator import LLMTranslator, TranslatorConfig, TranslatorError, failure_kind

SAID = ("你你你要你要读读，你你要读的话，你要读靠你去话吧，"
        "这是四个音都读出来，不是靠家，那你肯定是不是。")
LOOPED = "お、お、" + "お前は" * 200


def _translator() -> LLMTranslator:
    return LLMTranslator(TranslatorConfig(base_url="https://example.invalid/v1", api_key="x"))


def test_loop_is_detected_but_real_repetition_is_not():
    assert is_degenerate(LOOPED, SAID)
    assert len(collapse(LOOPED)) < 20
    assert not is_degenerate("は" * 100, "哈" * 80)
    assert not is_degenerate("今日はいい天気ですね", "今天天气不错")
    assert squeeze_stutter("啊啊啊啊啊啊好") == "啊啊啊好"
    assert squeeze_stutter("10000 wwwww") == "10000 wwwww"


def test_looped_reply_is_retried_with_a_penalty(monkeypatch):
    translator = _translator()
    bodies: list[dict] = []

    def post(body):
        bodies.append(body)
        text = "これは四つの音です" if "frequency_penalty" in body else LOOPED
        return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}

    monkeypatch.setattr(translator, "_post", post)
    assert translator.translate_window(SAID) == (SAID, "これは四つの音です")
    assert translator.last_window_reason == "repeat"
    assert len(bodies) == 2 and bodies[0]["max_tokens"] <= 512
    translator.close()


def test_looped_twice_is_collapsed(monkeypatch):
    translator = _translator()
    monkeypatch.setattr(translator, "_post",
                        lambda _b: {"choices": [{"message": {"content": LOOPED}}]})
    got = translator.translate_window(SAID)
    assert got is not None and len(got[1]) < 20
    translator.close()


def test_slow_request_gets_a_second_one(monkeypatch):
    translator = _translator()
    release = threading.Event()
    calls: list[int] = []

    def post(_body):
        calls.append(1)
        if len(calls) == 1:
            release.wait(5)
            raise TranslatorError("太慢")
        return {"choices": [{"message": {"content": "こんにちは"}}]}

    monkeypatch.setattr(translator, "_post", post)
    translator.deadline = time.monotonic() + 1.0
    assert translator.translate_window("你好") == ("你好", "こんにちは")
    assert len(calls) == 2
    release.set()
    translator.close()


def test_failure_kinds_are_told_apart():
    wrapped = TranslatorError("翻译请求失败")
    wrapped.__cause__ = httpx.ReadTimeout("x")
    assert failure_kind(wrapped) == "timeout"
    assert failure_kind(TranslatorError("HTTP 503 - busy")) == "http_503"
    assert failure_kind(httpx.ConnectError("x")) == "connect"


def test_edited_bubble_is_refreshed_and_new_text_waits_for_its_own_bubble():
    from lcsay.bubble_edit import BubbleEdit

    sent: list[str] = []
    cfg = SimpleNamespace(concurrency=1, batch_sentences=3, merge_below_chars=50, chunk_limit=140,
                          page_max=10, page_hold_s=0.0, show_source=False, separator="nl",
                          min_interval_s=0.0, timeout_s=2.0)

    class Echo:
        last_window_reason = ""

        def translate_window(self, sentence):
            return (sentence, "T:" + sentence)

    incr = IncrementalTranslator(lambda *_a: Echo(), lambda: cfg,
                                 send=lambda text, _gap, channel="mic": sent.append(text))
    incr.begin()
    incr.feed("一")
    assert incr.wait_drained(3)
    refreshed: list[str] = []
    finished: list[tuple[str, bool]] = []
    incr.hold()
    edit = BubbleEdit("T:一", refreshed.append,
                      lambda text, timed: (finished.append((text, timed)), incr.release()),
                      min_gap=0.0, keepalive=0.2, idle=30)
    incr.feed("二")
    time.sleep(0.6)
    assert sent == ["T:一"]                     # 排着队
    edit.update("改过的")
    time.sleep(0.4)
    edit.finish("改好了")
    assert incr.wait_drained(3)
    assert refreshed.count("T:一") >= 2 and "改过的" in refreshed and refreshed[-1] == "改好了"
    assert finished == [("改好了", False)]
    assert sent == ["T:一", "T:二"]             # 另起一条，没有接在改过的后面
    incr.end(wait_s=1)


def test_emptied_bubble_edit_clears_instead_of_restoring():
    from lcsay.bubble_edit import BubbleEdit

    sent: list[str] = []
    done: list[str] = []
    edit = BubbleEdit("hello", sent.append, lambda text, _t: done.append(text), min_gap=0.0)
    edit.update("")
    edit.finish("")
    edit.join(2.0)
    assert sent[-1] == "" and done == [""]

    sent.clear()
    edit = BubbleEdit("", sent.append, lambda text, _t: None)   # 本来就空：不用发清空
    edit.finish(None)
    edit.join(2.0)
    assert sent == []


def test_bench_recommends_the_faster_backend_and_skips_a_broken_gpu():
    from lcsay import asr_bench

    def builder(times):
        class Fake:
            def __init__(self, _path, backend):
                if times[backend] is None:
                    raise RuntimeError("no device")
                self.took = times[backend]

            def warmup(self):
                return 0.0

            def transcribe(self, pcm):
                assert pcm.size > 16000
                return SimpleNamespace(infer_seconds=self.took)

            def close(self):
                pass

        return Fake

    assert asr_bench.run("m", build=builder({"vulkan": 0.9, "cpu": 0.4})).recommended == "cpu"
    assert asr_bench.run("m", build=builder({"vulkan": 0.2, "cpu": 0.4})).recommended == "vulkan"
    assert asr_bench.run("m", build=builder({"vulkan": None, "cpu": 1.4})).recommended == "cpu"


def test_accent_and_scale_settings(tmp_path, monkeypatch):
    import os

    from lcsay.settings import Settings, read_ui_scale
    from lcsay.ui import theme
    from lcsay.ui.app import apply_ui_scale

    s = Settings.from_dict({"accent": "#123456", "ui_scale": 9})
    assert s.accent == "" and s.ui_scale == 1.5
    path = tmp_path / "config.json"
    path.write_text('{"ui_scale": 1.2}', encoding="utf-8")
    assert read_ui_scale(path) == 1.2 and read_ui_scale(tmp_path / "none.json") == 1.0

    monkeypatch.delenv("QT_SCALE_FACTOR", raising=False)
    monkeypatch.delenv("LCSAY_QT_SCALE", raising=False)
    apply_ui_scale(1.2)
    assert os.environ["QT_SCALE_FACTOR"] == "1.2"
    apply_ui_scale(1.0)                         # 重启出来的子进程：自己设过的要能撤掉
    assert "QT_SCALE_FACTOR" not in os.environ
    monkeypatch.setenv("QT_SCALE_FACTOR", "2")
    apply_ui_scale(1.2)
    assert os.environ["QT_SCALE_FACTOR"] == "2"

    try:
        theme.set_accent("#e5b93c")
        dark, light = theme.tokens_for("dark"), theme.tokens_for("light")
        assert dark.accent == "#e5b93c" and dark.accent_fg == "#08121b"
        assert light.accent != dark.accent and light.accent_fg == "#ffffff"
    finally:
        theme.set_accent("")
    assert theme.tokens_for("dark").accent == "#4da3ff"


def test_old_config_counts_as_a_picked_backend():
    from lcsay.settings import Settings

    assert Settings.from_dict({"asr_backend": "vulkan"}).asr_backend_picked
    assert not Settings().asr_backend_picked
    assert not Settings.from_dict(Settings().to_storage_dict()).asr_backend_picked


def test_failed_mic_sentence_sends_the_original():
    sent: list[str] = []
    lost: list[tuple[str, dict]] = []
    cfg = SimpleNamespace(concurrency=1, batch_sentences=1, merge_below_chars=0, chunk_limit=140,
                          page_max=10, page_hold_s=0.0, show_source=True, separator="nl",
                          min_interval_s=0.0, timeout_s=1.0)

    class Dead:
        last_window_reason = ""

        def translate_window(self, _sentence):
            return None

    def send(text, _gap, channel="mic"):
        sent.append(text)
        return {"args": [text]}

    incr = IncrementalTranslator(lambda *_a: Dead(), lambda: cfg, send=send,
                                 on_untranslated=lambda src, meta: lost.append((src, meta)))
    incr.begin()
    incr.feed("发不出去的话")
    assert incr.end(wait_s=5.0)["pending"] == 0
    deadline = time.time() + 3
    while not lost and time.time() < deadline:
        time.sleep(0.02)
    assert sent == ["发不出去的话"]
    assert lost[0][0] == "发不出去的话" and lost[0][1]["chatbox"]
    assert incr.published == []


def test_zoom_offers_restart_and_relaunches(qtbot, monkeypatch):
    from PySide6.QtWidgets import QWidget

    from lcsay.ui import app as app_module
    from lcsay.ui.widgets.appearance import ZoomControl

    parent = QWidget()
    qtbot.addWidget(parent)
    zoom = ZoomControl(1.0, 1.0, parent)
    assert zoom.apply.isHidden()
    zoom.plus.click()
    assert not zoom.apply.isHidden()
    zoom.minus.click()
    assert zoom.apply.isHidden()                    # 调回本次启动的比例就不用重启

    started: list[list[str]] = []
    monkeypatch.setattr(app_module.subprocess, "Popen", lambda cmd, **_kw: started.append(cmd))
    app_module.relaunch(["-v"])
    assert started[0][1:] == ["-m", "lcsay", "-v"]
