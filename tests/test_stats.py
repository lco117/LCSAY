from __future__ import annotations

import pytest
from PySide6.QtGui import QFontMetricsF

from lcsay.i18n import current_language, set_language, tr
from lcsay.stats import Stats
from lcsay.ui.pages.stats import ChannelBars
from lcsay.ui.widgets.stat_charts import font as _font


def _stats(tmp_path) -> Stats:
    return Stats.load(tmp_path / "stats.json")


def test_publish_accumulates_counters(tmp_path):
    st = _stats(tmp_path)
    st.record_publish("今天天气不错", "今日はいい天気", "ja", "zh", 240, 330)
    st.record_publish("再来一句", "もう一句", "ja", "zh", 200, 300)

    assert st.sentences == 2
    assert st.chars_target == len("今日はいい天気") + len("もう一句")
    assert st.avg_stt_ms == 220
    assert st.avg_translate_ms == 315
    assert st.by_target == {"ja": 2}
    assert st.today_sentences == 2


def test_session_and_model_counters(tmp_path):
    st = _stats(tmp_path)
    st.record_session_start()
    st.record_recording(30.0)
    st.record_recording(12.0)
    st.record_model_load("vulkan", 1.8)
    st.record_osc(3)
    st.record_clipboard()

    assert st.sessions == 1
    assert st.recording_seconds == 42.0
    assert st.longest_session == 30.0
    assert st.model_loads == 1
    assert st.asr_backend == "vulkan"
    assert st.osc_sent == 3
    assert st.clipboard_writes == 1


def test_guard_counters(tmp_path):
    st = _stats(tmp_path)
    st.record_guard(rejected=3, retries=1, failed=0)
    assert st.guard_rejected == 3
    assert st.retries == 1


def test_roundtrip_and_summary(tmp_path):
    path = tmp_path / "stats.json"
    st = Stats.load(path)
    st.record_session_start()
    st.record_recording(60)
    st.record_publish("原文", "译文", "en", "zh", 100, 200)
    st.save()

    back = Stats.load(path)
    summary = back.summary()
    assert summary["sentences"] == 1
    assert summary["chars_target"] == 2
    assert summary["active_days"] == 1
    assert summary["streak"] == 1
    assert summary["recent_days"][-1][1] == 1
    assert len(summary["recent_days"]) == 14


def test_recent_days_fills_gaps(tmp_path):
    st = _stats(tmp_path)
    days = st.recent_days(7)
    assert len(days) == 7
    assert all(count == 0 for _day, count in days)


def test_broken_file_starts_clean(tmp_path):
    path = tmp_path / "stats.json"
    path.write_text("{ not json", encoding="utf-8")
    assert Stats.load(path).sentences == 0

def test_page_counters(tmp_path):
    st = _stats(tmp_path)
    st.record_pages({"pages_sent": 5, "multi_page": 2, "pages_max": 3,
                     "page_hist": {"1": 2, "2": 1, "3": 1}})
    st.record_pages({"pages_sent": 2, "multi_page": 1, "pages_max": 2,
                     "page_hist": {"1": 1, "2": 1}})

    assert st.pages_sent == 7
    assert st.multi_page == 3
    assert st.pages_max == 3
    assert st.page_hist == {"1": 3, "2": 2, "3": 1}
    assert st.pages_per_batch == 7 / 6


def test_page_counters_survive_roundtrip(tmp_path):
    path = tmp_path / "stats.json"
    st = Stats.load(path)
    st.record_pages({"pages_sent": 3, "multi_page": 1, "pages_max": 2,
                     "page_hist": {"1": 1, "2": 1}})
    st.save()

    back = Stats.load(path)
    summary = back.summary()
    assert summary["pages_sent"] == 3
    assert summary["multi_page"] == 1
    assert summary["pages_max"] == 2
    assert summary["page_hist"] == {"1": 1, "2": 1}
    assert summary["pages_per_batch"] == 1.5


def test_channel_sentence_without_publish_is_counted(tmp_path):
    """图像识别「只看原文」那种不发布的一条也要进分通道统计。

    以前这种句子只在窗口里显示，stats.json 里一条都没有 —— 统计页的
    「屏幕文字」那一栏永远是 0，看起来像功能不存在。
    """
    st = _stats(tmp_path)
    st.record_channel_sentence("ocr", src="菜单：设置 / 退出")
    st.record_channel_sentence("ocr", src="再来一行")
    st.record_channel_sentence("speaker", src="こんにちは")

    channels = st.channel_summary()
    assert channels["ocr"]["sentences"] == 2
    assert channels["speaker"]["sentences"] == 1
    assert st.sentences == 3
    # 占比按句数算，三句加起来是 1
    assert round(sum(c["share"] for c in channels.values()), 6) == 1.0
    assert round(channels["ocr"]["share"], 4) == round(2 / 3, 4)


def test_channel_sentence_keeps_timings_when_given(tmp_path):
    st = _stats(tmp_path)
    st.record_channel_sentence("ocr", src="x", stt_ms=800, translate_ms=1200)
    info = st.channel_summary()["ocr"]
    assert info["avg_stt_ms"] == 800
    assert info["avg_translate_ms"] == 1200


@pytest.mark.parametrize("lang", ["zh", "en", "de", "es", "ru"])
def test_channel_bar_labels_fit_before_the_bars(qapp, lang):
    before = current_language()
    set_language(lang)
    try:
        metrics = QFontMetricsF(_font(11))
        for name in ("识别", "翻译"):
            assert 24 + metrics.horizontalAdvance(tr(name)) < ChannelBars.bar_origin()
    finally:
        set_language(before)
