"""「做成图片」：一段时间的统计、画出来的图、统计页里的弹窗。"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from lcsay import recap
from lcsay.history_store import HistoryStore
from lcsay.ui.recap_card import WIDTH, render, title_of
from lcsay.ui.theme import tokens_for

NOW = datetime(2026, 12, 23, 1, 30).timestamp()
DAY = 86400.0


@pytest.fixture
def store(tmp_path):
    made = HistoryStore(tmp_path / "history")
    yield made
    made.close()


def _talk(store: HistoryStore, at: float, world: str = "", mic=(), speaker=()) -> str:
    sid = store.new_session(at)
    if world:
        store.add_event(sid, "world", world, at)
    for i, text in enumerate(mic):
        store.add_line(sid, "mic", text, ts=at + i)
    for i, text in enumerate(speaker):
        store.add_line(sid, "speaker", text, ts=at + 100 + i)
    return sid


def test_ranges_start_at_local_month_and_year():
    assert datetime.fromtimestamp(recap.since_of("month", NOW)) == datetime(2026, 12, 1)
    assert datetime.fromtimestamp(recap.since_of("year", NOW)) == datetime(2026, 1, 1)
    assert recap.since_of("all", NOW) == 0.0


def test_top_phrase_ignores_punctuation_and_needs_repeats():
    assert recap.top_phrase(["好的！", "好的", "好的。", "真的假的"]) == ("好的", 3)
    assert recap.top_phrase(["好的", "好的"]) == ("", 0)             # 才两遍，不算口头禅
    assert recap.top_phrase(["嗯", "嗯", "嗯"]) == ("", 0)           # 一个字不算一句
    assert recap.top_phrase([]) == ("", 0)


def test_collect_counts_only_the_chosen_range(store):
    _talk(store, NOW, "咖啡馆", ["好的", "好的！", "好的。"], ["こんにちは"])
    _talk(store, NOW - 40 * DAY, "公园", ["上个月说的话"])
    _talk(store, NOW - 400 * DAY, "旧世界", ["去年说的话"])
    month = recap.collect(store, "month", NOW)
    assert (month.said, month.heard, month.days, month.sessions) == (3, 1, 1, 1)
    assert month.worlds == (("咖啡馆", 4),) and month.world_count == 1
    assert month.peak_hour == 1 and month.hours[1] == 4
    assert month.heard_langs == (("ja", 1),)
    assert (month.phrase, month.phrase_count) == ("好的", 3)
    assert month.best_day == "2026-12-23" and month.best_day_lines == 4
    assert recap.collect(store, "year", NOW).said == 4
    assert recap.collect(store, "all", NOW).said == 5


def test_nothing_in_range_is_empty(store):
    _talk(store, NOW - 40 * DAY, mic=["旧的"])
    assert recap.collect(store, "month", NOW).empty


def test_imported_sessions_are_not_mine(store):
    _talk(store, NOW, mic=["我的"])
    store.import_session({"started": NOW, "ended": NOW + 5, "uid": "someone-else"},
                         [{"ts": NOW, "channel": "mic", "src": "别人的"}], {})
    assert recap.collect(store, "all", NOW).said == 1


def test_picture_grows_with_its_sections(qtbot, store):
    sid = _talk(store, NOW, "一个名字特别特别长的世界" * 5, ["好的"] * 5, ["hello"] * 3)
    person = store.new_person(sid)
    store.show_person(person)
    store.rename_person(person, "小明")
    store.update_line(store.lines(sid)[-1]["id"], person=person)
    data = recap.collect(store, "month", NOW)
    assert data.people == (("小明", 1),) and title_of(data).startswith("2026-12")
    for theme in ("dark", "light"):
        tokens = tokens_for(theme)
        full = render(data, tokens, people=True)
        less = render(data, tokens, phrase=False)
        assert full.width() == less.width() == WIDTH
        assert full.height() > less.height() > 600
        assert full.pixelColor(2, full.height() - 2).name() == tokens.bg
    bare = recap.Recap("all", first="2026-12-01", last="2026-12-23", said=1)
    assert render(bare, tokens_for("dark")).height() > 500       # 什么都没有也画得出来


def test_panel_previews_saves_and_copies(qtbot, store, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from lcsay.settings import Settings
    from lcsay.ui.context import AppContext
    from lcsay.ui.dialogs.recap import RecapPanel

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path / "home"))
    ctx = AppContext(Settings())
    ctx.engine = SimpleNamespace(journal=SimpleNamespace(store=store))
    panel = RecapPanel(ctx)
    qtbot.addWidget(panel)
    qtbot.waitUntil(lambda: panel.data is not None, timeout=5000)
    assert panel.image is None and not panel.save_button.isEnabled()      # 还没聊过
    assert not panel.write(str(tmp_path / "none.png"))

    import time

    _talk(store, time.time(), "咖啡馆", ["好的"] * 3)
    panel.load("year")
    qtbot.waitUntil(lambda: panel.image is not None, timeout=5000)
    before = panel.image.height()
    panel.switches["worlds"].setChecked(False)
    assert panel.image.height() < before
    assert panel.file_name() == f"LCSAY-{datetime.now().year}.png"
    assert panel.write(str(tmp_path / "out")) and (tmp_path / "out.png").stat().st_size > 1000
    panel.copy()
    assert QApplication.clipboard().image().width() == WIDTH
    panel._show(panel._ticket - 1, None)                                   # 过时的结果不理
    assert panel.image is not None
