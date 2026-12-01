"""两条通道：各自的目标语言、各自的前文、各自的出口与统计。"""
from __future__ import annotations

from types import SimpleNamespace

from conftest import FakeTranslator

from lcsay.incr import IncrementalTranslator
from lcsay.stats import Stats


def cfg(**kw):
    base = dict(
        concurrency=2, context_sentences=1, batch_sentences=3, merge_below_chars=90,
        chunk_limit=140, page_max=10, page_dwell_s=5.0, show_source=True,
        separator="nl", min_interval_s=0.05,
        target_lang="en", source_lang="zh",
        speaker_target_lang="zh", speaker_source_lang="auto",
        ocr_target_lang="zh", ocr_source_lang="auto",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def build(fake, settings, published=None, sent=None, variants=None):
    def factory(settings_override=None):
        if variants is not None:
            variants.append(settings_override)
        return fake

    return IncrementalTranslator(
        translator_factory=factory,
        config_provider=lambda: settings,
        on_published=(
            (lambda d, s, m: published.append((d, s, m)))
            if published is not None else None),
        send=(
            lambda text, gap, channel="mic": sent.append((text, gap, channel))
            or {"address": "/chatbox/input", "args": [text, True, False]}
        ) if sent is not None else None,
    )


def test_speaker_channel_uses_its_own_target_language():
    fake = FakeTranslator()
    variants: list = []
    published: list = []
    incr = build(fake, cfg(), published=published, variants=variants)
    incr.begin()
    incr.feed("こんにちは", channel="speaker")
    incr.end(wait_s=5.0)
    # 第二路必须拿到"改过目标语言"的设置副本：speaker 是翻成中文，不是翻成英文
    used = [v for v in variants if v is not None]
    assert used and used[-1].target_lang == "zh"
    assert used[-1].source_lang == "zh"      # auto 不覆盖，沿用默认源语言
    assert published and published[0][2]["channel"] == "speaker"


def test_mic_channel_keeps_default_settings():
    fake = FakeTranslator()
    variants: list = []
    incr = build(fake, cfg(), variants=variants)
    incr.begin()
    incr.feed("你好", channel="mic")
    incr.end(wait_s=5.0)
    assert all(v is None for v in variants)      # 麦克风用原设置，不造副本


def test_non_mic_channel_is_not_throttled():
    fake = FakeTranslator()
    sent: list = []
    incr = build(fake, cfg(min_interval_s=3.5), sent=sent)
    incr.begin()
    incr.feed("第一句", channel="speaker")
    incr.feed("第二句", channel="speaker")
    incr.end(wait_s=5.0)
    # 系统声音进的是固定窗口，不该等 chatbox 的 3.5 秒最短停留
    assert sent and all(gap == 0.0 for _t, gap, _c in sent)
    assert all(channel == "speaker" for _t, _g, channel in sent)


def test_mic_channel_still_throttles():
    fake = FakeTranslator()
    sent: list = []
    incr = build(fake, cfg(min_interval_s=0.5), sent=sent)
    incr.begin()
    incr.feed("你好", channel="mic")
    incr.end(wait_s=5.0)
    assert sent and sent[0][2] == "mic"


def test_context_is_per_channel():
    fake = FakeTranslator()
    incr = build(fake, cfg())
    incr.begin()
    incr.feed("我说的话", channel="mic")
    incr.feed("对方说的话", channel="speaker")
    incr.feed("我又说一句", channel="mic")
    incr.end(wait_s=5.0)
    # 麦克风的第二句只能看到自己的上一句，不能把系统声音那句当上下文
    mic_calls = [c for c in fake.calls if c[1] != "对方说的话"]
    assert ["我说的话"] in [c[0] for c in mic_calls]
    same_call = next(c for c in mic_calls if c[1] == "我又说一句")
    assert "对方说的话" not in same_call[0]


def test_stats_split_by_channel():
    stats = Stats()
    stats.record_publish("a", "A", "en", "zh", stt_ms=100, translate_ms=200, channel="mic")
    stats.record_publish("b", "B", "zh", "ja", stt_ms=300, translate_ms=400, channel="speaker")
    stats.record_publish("c", "C", "zh", "ja", stt_ms=500, translate_ms=600, channel="speaker")
    data = stats.summary()
    assert data["by_channel"] == {"mic": 1, "speaker": 2}
    assert data["channels"]["mic"]["sentences"] == 1
    assert data["channels"]["mic"]["avg_stt_ms"] == 100.0
    assert data["channels"]["speaker"]["sentences"] == 2
    assert data["channels"]["speaker"]["avg_stt_ms"] == 400.0
    assert data["channels"]["speaker"]["avg_translate_ms"] == 500.0


def test_stats_default_channel_is_mic_backwards_compatible():
    stats = Stats()
    stats.record_publish("a", "A", "en", "zh", stt_ms=100, translate_ms=200)
    assert stats.summary()["by_channel"]["mic"] == 1
