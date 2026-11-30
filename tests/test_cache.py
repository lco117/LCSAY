"""译文缓存：命中、按目标语言隔离、容量与淘汰。"""
from __future__ import annotations

from lcsay.cache import TranslationCache, normalize


def test_normalize_collapses_whitespace():
    assert normalize("  a \n  b  ") == "a b"
    assert normalize("") == ""


def test_hit_and_miss_counters():
    cache = TranslationCache(capacity=4)
    assert cache.get("你好", "en") is None
    cache.put("你好", "en", "Hello")
    assert cache.get("你好", "en") == "Hello"
    snap = cache.snapshot()
    assert snap["hits"] == 1 and snap["misses"] == 1
    assert snap["hit_rate"] == 0.5


def test_target_language_is_part_of_key():
    cache = TranslationCache()
    cache.put("你好", "en", "Hello")
    cache.put("你好", "ja", "こんにちは")
    assert cache.get("你好", "en") == "Hello"
    assert cache.get("你好", "ja") == "こんにちは"
    assert cache.get("你好", "zh") is None


def test_whitespace_difference_still_hits():
    cache = TranslationCache()
    cache.put("  你好  世界 ", "en", "Hello world")
    assert cache.get("你好 世界", "en") == "Hello world"


def test_capacity_evicts_least_recently_used():
    cache = TranslationCache(capacity=2)
    cache.put("一", "en", "one")
    cache.put("二", "en", "two")
    assert cache.get("一", "en") == "one"       # 一 变成最近使用
    cache.put("三", "en", "three")              # 淘汰 二
    assert cache.get("二", "en") is None
    assert cache.get("一", "en") == "one"
    assert cache.get("三", "en") == "three"


def test_empty_values_are_not_cached():
    cache = TranslationCache()
    cache.put("", "en", "x")
    cache.put("空", "en", "  ")
    assert cache.snapshot()["size"] == 0


def test_zero_capacity_disables_cache():
    cache = TranslationCache(capacity=0)
    cache.put("你好", "en", "Hello")
    assert cache.get("你好", "en") is None
    assert cache.snapshot()["size"] == 0
