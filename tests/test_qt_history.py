"""会话历史页：列表、聊天气泡、面板开关、手动标记、声纹库与设置子页。"""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QLabel, QPushButton

from lcsay.history_store import RATE
from lcsay.i18n import current_language, set_language
from lcsay.journal import Journal
from lcsay.playback import Player
from lcsay.settings import Settings
from lcsay.speakers import NEW_PERSON
from lcsay.ui.context import AppContext
from lcsay.ui.history.common import guess_languages
from lcsay.ui.pages import PAGES, page_index
from lcsay.ui.pages.history import HistoryPage


class Stream:
    def start(self):
        pass

    stop = abort = close = start


class FakeEngine:
    def __init__(self, journal):
        self.journal = journal
        self.player = Player(opener=lambda _cb: Stream())


@pytest.fixture()
def page(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    settings = Settings(ui_lang="zh", history_audio=True)
    ctx = AppContext(settings)
    journal = Journal(lambda: settings, root=tmp_path / "history")
    ctx.engine = FakeEngine(journal)
    store = journal.store
    sid = store.new_session()
    mine = store.add_line(sid, "mic", "我说的话")
    store.add_translation(mine, "translated")
    theirs = store.add_line(sid, "speaker", "<b>对方</b>的话")
    mixed = store.add_line(sid, "speaker", "很多人混在一起")
    for line in (mine, theirs, mixed):
        store.save_audio(line, np.zeros(3 * RATE, np.float32))
    pid = store.new_person(sid)
    store.show_person(pid)
    store.update_line(theirs, person=pid, how="auto")
    store.add_print(pid, np.ones(4, np.float32), line=theirs, clip=np.zeros(RATE, np.float32))
    store.update_line(mixed, status="multi", parts=[
        {"s": 0, "e": RATE, "kind": "voice", "person": pid, "how": "auto", "text": "甲", "vec": ""},
        {"s": RATE, "e": 2 * RATE, "kind": "overlap", "person": None, "how": "", "text": "",
         "vec": ""}])
    widget = HistoryPage(ctx, PAGES[page_index("history")])
    qtbot.addWidget(widget)
    widget.resize(1000, 700)
    widget.show()
    widget.on_shown()
    widget.sid, widget.pid, widget.lines = sid, pid, (mine, theirs, mixed)
    yield widget
    widget.bar.stop()
    journal.close()
    set_language(previous)


def texts(widget):
    return [label.text() for label in widget.findChildren(QLabel)]


def test_list_shows_card_and_opens_chat(page, qtbot):
    assert list(page.sessions.cards) == [page.sid]
    assert "<b>对方</b>的话" in texts(page.sessions)
    page.sessions.cards[page.sid].clicked.emit()
    assert page.stack.currentWidget() is page.chat
    assert list(page.chat.bubbles) == list(page.lines)
    assert "<b>对方</b>的话" in texts(page.chat)


def test_filters_and_icon_only_panel_toggle(page, qtbot):
    page.open_session(page.sid)
    page.chat.set_filter("me")
    assert list(page.chat.bubbles) == [page.lines[0]]
    page.chat.set_filter(page.pid)
    assert list(page.chat.bubbles) == list(page.lines[1:])
    assert page.chat.panel_btn.text() == ""
    page.chat.panel_btn.click()
    assert page.chat.panel_btn.toolTip() == "展开面板"
    qtbot.waitUntil(page.chat.drawer.isHidden)
    assert page.chat.panel.width() == 300                  # 收起途中面板不变窄，字不重排
    page.chat.panel_btn.click()
    qtbot.waitUntil(lambda: page.chat.drawer.width() == 300)


def test_long_person_summary_does_not_widen_the_side_panel(page, qtbot):
    store = page.chat.hub.store
    for _ in range(11):
        line = store.add_line(page.sid, "speaker", "混合句")
        store.update_line(line, status="multi", parts=[
            {"s": 0, "e": RATE, "kind": "voice", "person": page.pid, "how": "auto", "text": "甲",
             "vec": ""}])
    store.set_library(page.pid)
    page.open_session(page.sid)
    qtbot.wait(50)
    assert page.chat.panel.horizontalScrollBar().maximum() == 0


def test_ear_plays_pauses_and_mutes_speaker_channel(page):
    page.open_session(page.sid)
    player = page.ctx.engine.player
    ear = page.chat.ears[page.lines[1]]
    ear.click()
    assert player.playing and page.bar.isVisible() and ear.shown_icon == "pause"
    assert page.chat.frames[page.lines[1]].property("playing")
    page.chat.refresh()                                 # 重画出来的新按钮也认得状态
    ear = page.chat.ears[page.lines[1]]
    assert ear.shown_icon == "pause"
    ear.click()
    assert player.paused and ear.shown_icon == "ear"
    ear.click()
    assert not player.paused
    page.bar.stop()
    assert not player.playing and ear.shown_icon == "ear"


def test_avatar_opens_assign_menu_and_unnamed_voice_shows_its_number(page):
    page.open_session(page.sid)
    assert page.lines[0] not in page.chat.avatars       # 自己那句不用指认
    assert page.chat.avatars[page.lines[1]].letter == "1"
    assert page.hub.letter({"id": 1, "number": 12, "name": ""}) == "12"
    assert not any(b.text() in ("指给…", "改…") for b in page.chat.findChildren(QPushButton))


def test_mark_segment_as_new_person_then_undo(page, qtbot):
    from lcsay.ui.history.segments import SegmentList

    page.open_session(page.sid)
    page.chat.toggle_editor(page.lines[2])
    store = page.hub.store
    rows = page.chat.findChildren(SegmentList)[-1]
    assert list(rows.pickers) == [0]                    # 没人认领的重叠段不列
    people = len(store.people())
    rows.choose(0, NEW_PERSON)
    qtbot.waitUntil(lambda: bool(page.chat.marks))
    assert store.line(page.lines[2])["parts"][0]["how"] == "manual"
    note = page.chat.bubbles[page.lines[2]][1].findChild(QLabel, "MarkNote")
    assert note is not None and note.text().startswith("已标记")
    page.chat.bubbles[page.lines[2]][1].findChild(QPushButton, "MarkUndo").click()
    qtbot.waitUntil(lambda: not page.chat.marks)
    part = store.line(page.lines[2])["parts"][0]
    assert (part["person"], part["how"]) == (page.pid, "auto")
    assert len(store.people()) == people                # 为它新建的人也收掉了


def test_assign_menu_has_no_enrich_toggle(page):
    from PySide6.QtCore import QPoint

    page.open_session(page.sid)
    menu = page.hub.person_menu(page, page.sid, None, lambda _p: None, QPoint(0, 0))
    assert "同时用来充实声纹" not in [a.text() for a in menu.actions()]
    menu.close()


def test_voices_and_setup_views(page):
    page.hub.apply_name(page.pid, "阿月")
    page.show_view(page.voices)
    assert "阿月" in texts(page.voices)
    assert any(b.text() == "移出" for b in page.voices.findChildren(QPushButton))
    page.show_view(page.setup)
    assert page.setup.download_btn.isEnabled()
    assert not page.ctx.settings.speaker_id_enabled


def test_guess_languages():
    assert guess_languages(["こんにちは", "你好", "你好吗", "hello", "…"]) == ["zh", "ja", "en"]
