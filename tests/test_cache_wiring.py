"""缓存接进逐句翻译：重复的一句不再走翻译器。"""
from __future__ import annotations

from types import SimpleNamespace

from conftest import FakeTranslator

from lcsay.incr import IncrementalTranslator


def cfg(**kw):
    base = dict(concurrency=1, context_sentences=0, batch_sentences=1,
                merge_below_chars=0, chunk_limit=140, page_max=10, page_dwell_s=5.0,
                show_source=False, separator="nl", min_interval_s=0.0,
                target_lang="en", source_lang="zh", cache_enabled=True, cache_size=64)
    base.update(kw)
    return SimpleNamespace(**base)


def test_repeated_sentence_hits_cache(monkeypatch):
    fake = FakeTranslator()
    settings = cfg()
    incr = IncrementalTranslator(
        translator_factory=lambda *_: fake,
        config_provider=lambda: settings,
        on_published=None, send=None)
    incr.begin()
    incr.feed("确定")
    incr.feed("确定")
    snap = incr.end(wait_s=5.0)["snapshot"]
    assert snap["published"] == 2
    assert len(fake.calls) == 1              # 第二次没有再请求
    assert snap["cache_hits"] == 1


def test_cache_disabled_still_translates_each_time():
    fake = FakeTranslator()
    settings = cfg(cache_enabled=False)
    incr = IncrementalTranslator(
        translator_factory=lambda *_: fake,
        config_provider=lambda: settings,
        on_published=None, send=None)
    incr.begin()
    incr.feed("确定")
    incr.feed("确定")
    incr.end(wait_s=5.0)
    assert len(fake.calls) == 2
