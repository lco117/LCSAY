"""统计页从会话历史里算的几样，以及没开功能时的占位。"""

from __future__ import annotations

import time
from types import SimpleNamespace

from lcsay.history_insights import collect, script_lang
from lcsay.history_store import HistoryStore
from lcsay.stats import Stats


def test_script_lang():
    assert [script_lang(t) for t in ("こんにちは", "你好", "hello", "안녕", "привет", "123")] == [
        "ja", "zh", "en", "ko", "ru", ""]


def test_collect_counts_own_sessions(tmp_path):
    store = HistoryStore(tmp_path)
    now = time.time()
    sid = store.new_session(now)
    store.add_event(sid, "world", "咖啡馆", now)
    store.add_line(sid, "mic", "你好", ts=now)
    heard = store.add_line(sid, "speaker", "こんにちは", ts=now + 1)
    named = store.new_person(sid)
    store.show_person(named)
    store.rename_person(named, "小明")
    store.update_line(heard, person=named)
    other = store.new_session(now + 100)           # 没进房记录，只有会话上的世界名
    store.set_world(other, "公园")
    store.add_line(other, "mic", "hello", ts=now + 100)

    found = collect(store)
    assert sum(found["hours"]) == 3
    assert found["mine"] == {"zh": 1, "en": 1} and found["heard"] == {"ja": 1}
    assert found["people"] == [("小明", 1)]
    assert found["worlds"] == [("咖啡馆", 2, 1), ("公园", 1, 1)]
    store.close()


def test_stats_daily_series():
    stats = Stats()
    stats.record_publish("你好", "hello", "en", "zh")
    stats.record_recording(90)
    summary = stats.summary()
    assert summary["recent_chars"][-1][1] == 5 and summary["recent_seconds"][-1][1] == 90
    assert len(summary["calendar"]) == 90 and summary["calendar"][-1][1:] == (1, 90.0)


def test_page_points_to_the_switch_that_is_off(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    from lcsay.i18n import current_language, set_language
    from lcsay.settings import Settings
    from lcsay.ui.context import AppContext
    from lcsay.ui.pages import PAGES, page_index
    from lcsay.ui.pages.stats import StatsPage

    previous = current_language()
    set_language("zh")
    ctx = AppContext(Settings(ui_lang="zh", history_enabled=False))
    ctx.engine = SimpleNamespace(stats=Stats())
    page = StatsPage(ctx, PAGES[page_index("stats")])
    qtbot.addWidget(page)
    gone: list[str] = []
    ctx.navigate.connect(gone.append)
    page.on_shown()
    page.people_slot.button.click()
    ctx.settings.history_enabled = True
    ctx.settings.vrchat_roster_enabled = False
    page.on_shown()
    page.worlds_slot.button.click()
    assert gone == ["history/setup", "speaker/roster"]
    page.grab()
    set_language(previous)
