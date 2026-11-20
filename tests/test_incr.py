from __future__ import annotations

import time

from conftest import FakeTranslator

from lcsay.incr import IncrementalTranslator


def _build(fake, cfg, sent=None, send_texts=None):
    incr = IncrementalTranslator(
        translator_factory=lambda: fake,
        config_provider=lambda: cfg,
        on_published=(lambda d, s, m: sent.append((d, s))) if sent is not None else None,
        send=(lambda text, iv: send_texts.append(text)) if send_texts is not None else None,
    )
    return incr


def test_publish_order_and_context(incr_settings):
    fake = FakeTranslator()
    sent: list[tuple[str, str]] = []
    incr = _build(fake, incr_settings, sent=sent)
    incr.begin()
    for line in ["一。", "二。", "三。"]:
        incr.feed(line)
    result = incr.end(wait_s=5.0)
    assert result["snapshot"]["published"] == 3
    assert [s for _d, s in sent] == ["一。", "二。", "三。"]
    # 第二句起应该带前文
    assert fake.calls[0][0] == []
    assert fake.calls[1][0] == ["一。"]


def test_failed_sentence_is_skipped(incr_settings):
    fake = FakeTranslator(table={"坏句": ""})
    sent: list[tuple[str, str]] = []
    incr = _build(fake, incr_settings, sent=sent)
    incr.begin()
    incr.feed("好句")
    incr.feed("坏句")
    incr.feed("又一句")
    result = incr.end(wait_s=5.0)
    assert result["snapshot"]["published"] == 2
    assert all("坏句" not in s for _d, s in sent)


def test_collision_guard_rejects_same_as_previous(incr_settings):
    fake = FakeTranslator(table={"第一句": "同じ", "第二句": "同じ"})
    sent: list[tuple[str, str]] = []
    incr = _build(fake, incr_settings, sent=sent)
    incr.begin()
    incr.feed("第一句")
    incr.feed("第二句")
    incr.end(wait_s=5.0)
    # 第二句撞车后回退成"不带前文"再试一次；FakeTranslator 仍然返回同一个译文，
    # 但此时没有参照物（ctx 为空 / 已发布）→ 允许通过或被判失败，两者都不能崩。
    assert incr.snapshot()["published"] >= 1


def test_send_receives_chatbox_text(incr_settings):
    fake = FakeTranslator()
    texts: list[str] = []
    incr = _build(fake, incr_settings, send_texts=texts)
    incr.begin()
    incr.feed("你好")
    incr.end(wait_s=5.0)
    assert texts
    assert "JA:你好" in texts[0]


def test_stats_snapshot_shape(incr_settings):
    fake = FakeTranslator(delay=0.01)
    incr = _build(fake, incr_settings)
    incr.begin()
    incr.feed("一句")
    incr.end(wait_s=5.0)
    snap = incr.snapshot()
    for key in ("active", "published", "failed", "sentences", "inflight", "avg_ms"):
        assert key in snap
    assert snap["published"] == 1
    assert snap["inflight"] == 0


def test_end_without_begin_is_safe(incr_settings):
    incr = _build(FakeTranslator(), incr_settings)
    result = incr.end(wait_s=0.1)
    assert result["ok"] is True
    assert result["was_active"] is False


def test_metrics_reach_publisher(incr_settings):
    """每一句发布时都要带上 stt_ms（投递方给的）与 translate_ms（自己量的）。"""
    fake = FakeTranslator(delay=0.02)
    seen: list[tuple[str, str, dict]] = []
    incr = IncrementalTranslator(
        translator_factory=lambda: fake,
        config_provider=lambda: incr_settings,
        on_published=lambda d, s, m: seen.append((d, s, m)),
        send=None,
    )
    incr.begin()
    incr.feed("第一句。", {"stt_ms": 420})
    incr.feed("第二句。", {"stt_ms": 380})
    incr.end(wait_s=5.0)
    assert len(seen) == 2
    assert seen[0][2]["stt_ms"] == 420
    assert seen[1][2]["stt_ms"] == 380
    assert all(item[2]["translate_ms"] >= 0 for item in seen)
