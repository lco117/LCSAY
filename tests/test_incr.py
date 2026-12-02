from __future__ import annotations

from types import SimpleNamespace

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


def test_sent_payloads_reach_publish_metrics(incr_settings):
    """send 的返回值（报文记录）要挂回这一批每句的 metrics，供界面显示。"""
    fake = FakeTranslator()
    published: list[dict] = []
    incr = IncrementalTranslator(
        translator_factory=lambda: fake,
        config_provider=lambda: incr_settings,
        on_published=lambda d, s, m: published.append(m),
        send=lambda text, iv: {"address": "/chatbox/input", "args": [text, True, False]},
    )
    incr.begin()
    incr.feed("你好")
    incr.end(wait_s=5.0)
    assert published
    payloads = published[0]["chatbox"]
    assert payloads and payloads[0]["address"] == "/chatbox/input"
    assert payloads[0]["args"][0]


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


def test_repeated_sentence_is_published(incr_settings):
    """乐观输出：和上文一模一样也照发（用户会说重复的话，旧撞车守卫会吞掉第二句）。"""
    fake = FakeTranslator(table={"第一句": "同じ", "第二句": "同じ"})
    sent: list[tuple[str, str]] = []
    incr = _build(fake, incr_settings, sent=sent)
    incr.begin()
    incr.feed("第一句")
    incr.feed("第二句")
    incr.end(wait_s=5.0)
    assert incr.snapshot()["published"] == 2
    assert [s for _d, s in sent] == ["第一句", "第二句"]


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

def test_page_counters_track_single_page(incr_settings):
    """一句短句 = 一页：pages_sent 跟着走，直方图记在 "1" 桶。"""
    fake = FakeTranslator()
    texts: list[str] = []
    incr = _build(fake, incr_settings, send_texts=texts)
    incr.begin()
    incr.feed("你好")
    incr.end(wait_s=5.0)
    snap = incr.snapshot()
    assert snap["pages_sent"] == 1
    assert snap["multi_page"] == 0
    assert snap["pages_max"] == 1
    assert snap["page_hist"] == {"1": 1}


def test_page_counters_track_multi_page(incr_settings):
    """超长译文会翻好几页：页数、多页批次、直方图都要记上。"""
    long_text = "あ" * 400
    fake = FakeTranslator(table={"长句": long_text})
    texts: list[str] = []
    incr = _build(fake, incr_settings, send_texts=texts)
    incr.begin()
    incr.feed("长句")
    incr.end(wait_s=5.0)
    snap = incr.snapshot()
    assert len(texts) == snap["pages_sent"] > 1
    assert snap["multi_page"] == 1
    assert snap["pages_max"] == snap["pages_sent"]
    assert sum(snap["page_hist"].values()) == 1
    assert all(len(t) <= 140 for t in texts)


def test_page_histogram_buckets_four_plus(incr_settings):
    """4 页以上并进 "4+" 桶，避免长尾把字典撑开。"""
    fake = FakeTranslator(table={"超长": "あ" * 1200})
    texts: list[str] = []
    incr = _build(fake, incr_settings, send_texts=texts)
    incr.begin()
    incr.feed("超长")
    incr.end(wait_s=5.0)
    snap = incr.snapshot()
    assert snap["pages_max"] >= 4
    assert snap["page_hist"].get("4+") == 1
    assert set(snap["page_hist"]) == {"4+"}

def test_page_max_truncates_long_sentence(incr_settings):
    """page_max 兜底：极端长句不会被翻成十几页拖死发布线程。"""
    cfg = SimpleNamespace(**vars(incr_settings))
    cfg.page_max = 3
    fake = FakeTranslator(table={"超长": "あ" * 2000})
    texts: list[str] = []
    incr = _build(fake, cfg, send_texts=texts)
    incr.begin()
    incr.feed("超长")
    incr.end(wait_s=5.0)
    snap = incr.snapshot()
    assert snap["pages_sent"] == 3
    assert snap["pages_max"] == 3
    assert len(texts) == 3
    assert texts[-1].endswith("…")
    assert all(len(t) <= 140 for t in texts)


def test_multi_page_uses_page_dwell(incr_settings):
    """翻页时每页用 page_dwell_s；单页仍走长度动态值。"""
    cfg = SimpleNamespace(**vars(incr_settings))
    cfg.page_dwell_s = 5.0
    fake = FakeTranslator(table={"长句": "あ" * 400, "短句": "短"})
    gaps: list[float] = []

    incr = IncrementalTranslator(
        translator_factory=lambda: fake,
        config_provider=lambda: cfg,
        on_published=None,
        send=lambda text, iv: gaps.append(iv),
    )
    incr.begin()
    incr.feed("短句")
    incr.end(wait_s=5.0)
    assert gaps and all(g < 5.0 for g in gaps)      # 单页：3~5 秒动态

    gaps.clear()
    incr2 = IncrementalTranslator(
        translator_factory=lambda: fake,
        config_provider=lambda: cfg,
        on_published=None,
        send=lambda text, iv: gaps.append(iv),
    )
    incr2.begin()
    incr2.feed("长句")
    incr2.end(wait_s=5.0)
    assert len(gaps) > 1
    assert all(g == 5.0 for g in gaps)              # 多页：固定 page_dwell_s


def test_logs_never_contain_transcript_text(incr_settings, caplog):
    """隐私：滚动日志是要发给别人排错的，里面不能有用户说过的话（任何级别都不行）。"""
    import logging

    secret_src, secret_dst = "绝密原文甲乙丙", "TOP-SECRET-TRANSLATION"
    fake = FakeTranslator(table={secret_src: secret_dst, "坏句机密": ""})
    caplog.set_level(logging.DEBUG)
    # 一条已发送、一条翻译失败、一条「已关闭 OSC」（send=None）三条路径都走一遍
    for sent_cb in (lambda text, iv: None, None):
        incr = IncrementalTranslator(
            translator_factory=lambda: fake, config_provider=lambda: incr_settings,
            send=sent_cb)
        incr.begin()
        incr.feed(secret_src)
        incr.feed("坏句机密")
        incr.end(wait_s=5.0)
    text = caplog.text
    for needle in (secret_src, secret_dst, "坏句机密"):
        assert needle not in text
    assert "字符" in text                       # 但长度信息还在，排错够用
