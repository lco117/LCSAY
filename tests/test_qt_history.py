"""会话历史页：列表、聊天气泡、面板开关、手动标记、声纹库与设置子页。"""

from __future__ import annotations

import threading

import numpy as np
import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton

from lcsay.history_store import RATE
from lcsay.i18n import current_language, set_language
from lcsay.journal import Journal
from lcsay.playback import Player
from lcsay.settings import Settings
from lcsay.speakers import NEW_PERSON
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import voice_models
from lcsay.ui.history.common import guess_languages
from lcsay.ui.pages import PAGES, page_index
from lcsay.ui.pages.history import HistoryPage
from lcsay.ui.widgets.speaker_id import SpeakerIdCard
from lcsay.voiceprint import Analysis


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
    settings = Settings(ui_lang="zh", history_audio=True, record_consent=True,
                        voiceprint_consent=True)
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
    qtbot.waitUntil(lambda: sid in widget.sessions.cards, timeout=5000)      # 后台查好才画
    widget.sid, widget.pid, widget.lines = sid, pid, (mine, theirs, mixed)
    yield widget
    widget.bar.stop()
    journal.close()
    set_language(previous)


def texts(widget):
    return [label.text() for label in widget.findChildren(QLabel)]


def test_list_shows_card_and_opens_chat(page, qtbot):
    assert list(page.sessions.cards) == [page.sid]
    assert "#1  <b>对方</b>的话" in texts(page.sessions)       # 尖括号原样显示
    assert "我说的话" not in texts(page.sessions)              # 卡片上不放开头那句
    page.sessions.cards[page.sid].clicked.emit()
    assert page.stack.currentWidget() is page.chat
    assert list(page.chat.bubbles) == list(page.lines)
    assert "<b>对方</b>的话" in texts(page.chat)


def test_picking_several_lines(page, qtbot, monkeypatch):
    from lcsay.ui.history import chat_view
    from lcsay.ui.history.pick import PickCover

    page.open_session(page.sid)
    chat, (mine, theirs, mixed) = page.chat, page.lines
    qtbot.waitUntil(lambda: set(chat.bubbles) == {mine, theirs, mixed})
    made: list = []
    monkeypatch.setattr(chat_view, "show_talk_image", lambda _h, _s, ids: made.append(ids))
    assert chat.pick_bar.isHidden()
    chat.start_picking(theirs)
    assert not chat.pick_bar.isHidden() and "1" in chat.pick_bar.count.text()
    qtbot.mouseClick(chat.bubbles[mine][1].findChild(PickCover), Qt.MouseButton.LeftButton)
    chat.pick_bar.image.click()
    assert made == [[mine, theirs]]
    chat.toggle_pick(mine)
    chat.toggle_pick(mixed, through=True)                   # Shift：从刚点的那句选到这句
    assert chat.picked == {mine, theirs, mixed}
    chat.pick_bar.star.click()
    store = page.ctx.engine.journal.store
    assert all(store.line(n)["star"] for n in page.lines) and chat.picked       # 重画后还在多选
    assert all(chat.bubbles[n][1].findChild(PickCover) is not None for n in page.lines)
    for number in page.lines:
        chat.toggle_pick(number)
    assert not chat.pick_bar.image.isEnabled()
    chat.pick_bar.done.click()
    assert chat.picked is None and chat.pick_bar.isHidden()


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
    ear.click()                                         # 先弹出菜单：仅自己听 / 同时送进 CABLE
    labels = [a.text() for a in page.chat.ear_popup.actions()]
    assert labels[0] == "仅自己听" and labels[1].startswith("同时送进 CABLE")
    page.chat.ear_popup.actions()[0].trigger()
    page.chat.ear_popup.close()                         # 真点的时候菜单自己会收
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

    offers: list[tuple] = []
    page.ctx.offered.connect(lambda text, action, run: offers.append((text, action, run)))
    page.open_session(page.sid)
    page.chat.toggle_editor(page.lines[2])
    store = page.hub.store
    rows = page.chat.findChildren(SegmentList)[-1]
    assert list(rows.pickers) == [0]                    # 没人认领的重叠段不列
    people = len(store.people())
    rows.choose(0, NEW_PERSON)
    qtbot.waitUntil(lambda: bool(offers))
    assert store.line(page.lines[2])["parts"][0]["how"] == "manual"
    text, action, run = offers[0]
    assert text.startswith("已标为 ") and action == "撤销"
    run()
    qtbot.waitUntil(lambda: store.line(page.lines[2])["parts"][0]["how"] == "auto")
    assert store.line(page.lines[2])["parts"][0]["person"] == page.pid
    assert len(store.people()) == people                # 为它新建的人也收掉了


def test_chat_bubbles_hug_their_text(page, qtbot):
    from PySide6.QtWidgets import QFrame

    store = page.hub.store
    short = store.add_line(page.sid, "speaker", "好")
    long = store.add_line(page.sid, "speaker", "这是一句长得多的话，" * 12)
    page.open_session(page.sid)

    def width(number):
        return page.chat.bubbles[number][1].findChild(QFrame, "BubbleFrame").width()

    qtbot.waitUntil(lambda: width(long) > 200)
    assert width(short) < 80
    assert width(long) <= page.chat.bubbles[long][1].width() * 0.75


def test_session_cards_have_names_stars_and_search(page, qtbot):
    store = page.hub.store
    other = store.new_session()
    store.add_line(other, "speaker", "完全不同的另一场话题")
    page.refresh()

    def title(sid):
        return page.sessions.cards[sid].findChild(QLabel, "SessionTitle").text()

    assert title(page.sid).startswith("#1  ") and title(other) == "#2  完全不同的另一场话题"
    page.hub.apply_name(page.pid, "阿月")
    assert title(page.sid) == "#1  和 阿月"
    page.hub.apply_title(page.sid, "周末闲聊")
    assert title(page.sid) == "#1  周末闲聊"
    for query in ("周末", "#1", "阿月"):
        page.sessions.search.setText(query)
        page.sessions.render_list()
        assert list(page.sessions.cards) == [page.sid], query
    page.sessions.search.setText("")
    page.hub.set_favorite(other, True)
    page.sessions.favorite.setChecked(True)
    assert list(page.sessions.cards) == [other]
    page.sessions.favorite.setChecked(False)
    page.resize(1000, 700)
    qtbot.waitUntil(lambda: page.sessions.columns >= 2)
    page.resize(420, 700)
    qtbot.waitUntil(lambda: page.sessions.columns == 1)
    page.open_session(page.sid)
    assert page.chat.title.text() == "#1  周末闲聊" and not page.chat.star.isChecked()
    page.chat.star.click()
    assert store.session(page.sid)["pinned"] and page.chat.star.isChecked()


def test_card_bars_are_split_by_speaker_over_time(page):
    from lcsay.ui.history.common import ActivityBars, activity

    voices = [(0.0, [("me", 0)]), (1.0, [("person", 1), ("unknown", 0)]), (100.0, [("me", 0)])]
    slots = activity(voices, 4)
    assert slots[0] == {("me", 0): 1.0, ("person", 1): 0.5, ("unknown", 0): 0.5}
    assert slots[1] == slots[2] == {} and slots[3] == {("me", 0): 1.0}
    store = page.hub.store
    # 三句：我、认出来的人、一句切段里一半认出来
    found = [keys for _ts, keys in store.voices(page.sid)]
    assert found == [[("me", 0)], [("person", page.pid)], [("person", page.pid)]]
    bars = page.sessions.cards[page.sid].findChild(ActivityBars)
    colors = {c for column in bars.columns for _w, c in column}
    assert len(colors) == 2                             # 我和他两种颜色


def test_list_can_switch_to_rows_and_remembers(page, qtbot):
    from lcsay.ui.history.common import ShareBar

    assert page.ctx.settings.history_view == "cards"
    page.sessions.views["rows"].click()
    assert page.ctx.settings.history_view == "rows"
    row = page.sessions.cards[page.sid]
    bar = row.findChild(ShareBar)
    assert sorted(w for w, _c in bar.parts) == [1.0, 2.0]      # 按句数分
    assert row.findChild(QLabel, "SessionTitle").text() == "<b>对方</b>的话"
    page.resize(1100, 700)
    qtbot.waitUntil(lambda: all(not c.isHidden() for c in page.sessions.rows[1]))
    page.resize(560, 700)
    qtbot.waitUntil(lambda: page.sessions.rows[1][5].isHidden())
    with qtbot.waitSignal(page.sessions.opened):
        row.clicked.emit()
    page.sessions.views["cards"].click()
    assert page.ctx.settings.history_view == "cards" and not page.sessions.rows


def test_rows_view_can_group_by_room(page, qtbot):
    page.sessions.views["rows"].click()
    assert page.sessions.group.isEnabled()              # 列表里也能用（按钮藏在筛选面板里）
    page.sessions.group.setChecked(True)
    heads = [w.text() for w in page.sessions.findChildren(QLabel)
             if w.property("role") == "kicker" and "1" in w.text()]
    assert heads and page.sid in page.sessions.cards    # 多了房间名一行，会话行还在
    page.sessions.group.setChecked(False)
    assert page.sid in page.sessions.cards


def test_playing_a_whole_session_shows_no_time_label(page, qtbot):
    page.sessions._play(page.sid)
    assert page.bar.current is not None and page.bar.who.isHidden()
    page.bar.stop()


def test_speaker_model_card_shows_only_what_can_be_done_now(page):
    view = SpeakerIdCard(page.ctx, page)
    assert not view.download_btn.isHidden() and view.cancel_btn.isHidden()
    assert view.progress.isHidden() and view.hint.isHidden()
    assert "自动下载" in view.model_card.title_tip.accessibleName()
    view.voice._cancel = threading.Event()
    view.voice._on_event("speaker_model_progress", {"percent": 50, "have": 5, "total": 10})
    assert view.progress.value() == 50 and not view.progress.isHidden()
    assert "/" in view.hint.text()
    assert not view.cancel_btn.isHidden() and view.download_btn.isHidden()
    view.voice._on_event("speaker_model_done", {"canceled": True})
    assert "已中断" in view.hint.text() and view.cancel_btn.isHidden()


def test_missing_speaker_model_is_downloaded_when_needed(page, qtbot, monkeypatch):
    from lcsay import speaker_models

    asked: list[bool] = []
    monkeypatch.setattr(speaker_models, "download", lambda *_a, **_k: asked.append(True))
    voice = voice_models(page.ctx)
    page.ctx.settings.speaker_id_enabled = False
    page.ctx.bridge.post("speaker_state", {"on": True})
    qtbot.wait(50)
    assert not asked                                    # 关着识别不下
    page.ctx.settings.speaker_id_enabled = True
    page.ctx.bridge.post("speaker_state", {"on": True})
    qtbot.waitUntil(lambda: bool(asked) and not voice.busy)
    voice._declined = True                              # 按过中断：不再自己下
    page.ctx.bridge.post("speaker_model_needed", {})
    qtbot.wait(50)
    assert len(asked) == 1


def test_voice_samples_are_collapsed_until_clicked(page, qtbot):
    page.open_session(page.sid)
    people = page.chat.panel.people
    people._pick(page.pid)
    qtbot.waitUntil(lambda: people.rows[page.pid].isVisibleTo(people))     # 等人物行画出来

    def removes():
        return [b for b in people.findChildren(QPushButton)
                if b.text() == "移出" and not b.parentWidget().isHidden() and b.isVisibleTo(people)]

    assert not people.samples_open and not removes()
    row, width = people.rows[page.pid], page.chat.panel.widget().width()
    people.findChildren(QPushButton, "SamplesToggle")[-1].click()
    assert people.samples_open and removes()
    # 只加样本，上面的人不重建；滚动条一直占着位置，内容不会忽宽忽窄（以前会抖一下）
    assert people.rows[page.pid] is row and row.isVisibleTo(people)
    assert page.chat.panel.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOn
    assert page.chat.panel.widget().width() == width
    people.toggle_samples()
    assert not removes() and people.rows[page.pid] is row


def add_mixed(page, people):
    store = page.hub.store
    line = store.add_line(page.sid, "speaker", "两个人的话")
    store.save_audio(line, np.zeros(3 * RATE, np.float32))
    store.update_line(line, status="multi", parts=[
        {"s": i * RATE, "e": (i + 1) * RATE, "kind": "voice", "person": pid,
         "how": "manual" if pid else "", "text": "段", "vec": ""}
        for i, pid in enumerate(people)])
    return line


def test_only_one_split_line_open_and_avatars_follow_parts(page):
    from lcsay.ui.history.common import AvatarStack, is_unmarked

    store = page.hub.store
    other = store.new_person(page.sid)
    store.show_person(other)
    store.rename_person(other, "阿月")
    both = add_mixed(page, [page.pid, other])
    half = add_mixed(page, [page.pid, None])
    page.open_session(page.sid)
    shown = {p["id"]: p for p in store.people()}
    assert not is_unmarked(store.line(both), shown) and is_unmarked(store.line(half), shown)
    face = page.chat.avatars[both]
    assert isinstance(face, AvatarStack) and [x for x, _c in face.faces] == ["1", "阿"]
    assert [x for x, _c in page.chat.avatars[half].faces] == ["1", "?"]
    assert "阿月" in [x.text() for x in page.chat.bubbles[both][1].findChildren(QLabel)]
    page.chat.toggle_editor(both)
    page.chat.toggle_editor(half)
    assert page.chat.editing == {half}
    page.chat.avatars[half].clicked.emit()              # 再点头像收起
    assert page.chat.editing == set()


def test_scrolling_to_top_loads_older_lines_in_place(page, qtbot):
    from lcsay.ui.history import chat_view

    store = page.hub.store
    sid = store.new_session()
    ids = [store.add_line(sid, "speaker", f"第 {i} 句") for i in range(230)]
    page.open_session(sid)
    bar = page.chat.scroller.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0 and bar.value() == bar.maximum())
    assert list(page.chat.bubbles) == ids[-chat_view.FIRST_SIZE:]       # 先画最后几句
    qtbot.waitUntil(lambda: list(page.chat.bubbles) == ids[-chat_view.PAGE_SIZE:]
                    and page.chat._settling == 0, timeout=2000)      # 排版途中的滚动不算用户滚的
    assert not any("更早" in b.text() for b in page.chat.findChildren(QPushButton))
    oldest = ids[-chat_view.PAGE_SIZE]
    bar.setValue(0)
    qtbot.waitUntil(lambda: len(page.chat.bubbles) == 2 * chat_view.PAGE_SIZE
                    and page.chat._settling == 0)
    assert bar.value() > chat_view.LOAD_AT_PX            # 没有跳到最上面
    assert 0 <= page.chat.bubbles[oldest][1].y() - bar.value() < 40


def test_opening_another_session_from_the_list_draws_one_page_only(page, qtbot):
    """重画途中的滚动信号不能当成「滚到顶了」：以前会再叠一页、整个画两遍。"""
    from lcsay.ui.history import chat_view

    store = page.hub.store
    sids = [store.new_session(), store.new_session()]
    for name in ("世界一", "世界二"):           # 两个世界才露出跳转按钮：显隐它会冲刷布局
        store.add_event(sids[1], "world", name, 1.0)
    for sid in sids:
        for i in range(3 * chat_view.PAGE_SIZE):
            store.add_line(sid, "speaker", f"第 {i} 句")
    for sid in sids:
        page.show_view(page.sessions)
        qtbot.wait(20)
        page.open_session(sid)
        assert len(page.chat.bubbles) == chat_view.FIRST_SIZE
        qtbot.waitUntil(lambda: len(page.chat.bubbles) >= chat_view.PAGE_SIZE
                        and page.chat._settling == 0)
        assert len(page.chat.bubbles) == chat_view.PAGE_SIZE


def test_assign_menu_has_no_enrich_toggle(page):
    from PySide6.QtCore import QPoint

    page.open_session(page.sid)
    menu = page.hub.person_menu(page, page.sid, None, lambda _p: None, QPoint(0, 0))
    assert "同时用来充实声纹" not in [a.text() for a in menu.actions()]
    menu.close()


def test_voices_and_setup_views(page, qtbot):
    page.hub.apply_name(page.pid, "阿月")
    page.show_view(page.voices)
    assert "阿月" in texts(page.voices)
    page.voices.people.toggle_samples()
    assert any(b.text() == "移出" for b in page.voices.findChildren(QPushButton))
    page.show_view(page.setup)
    with qtbot.waitSignal(page.ctx.navigate) as jump:
        page.setup.moved_btn.click()
    assert jump.args == ["speaker/voice_id"]


def test_speaker_id_card_links_voices_and_turns_history_on(page, qtbot):
    card = SpeakerIdCard(page.ctx, page)
    assert card.history_off.isHidden() and not page.ctx.settings.speaker_id_enabled
    with qtbot.waitSignal(page.ctx.navigate) as jump:
        card.voices_btn.click()
    assert jump.args == ["history/voices"]
    page.show_sub("voices")
    assert page.stack.currentWidget() is page.voices
    page.ctx.settings.history_enabled = False
    card.refresh()
    assert not card.history_off.isHidden()
    card._enable_history()
    assert page.ctx.settings.history_enabled and card.history_off.isHidden()


def test_guess_languages():
    assert guess_languages(["こんにちは", "你好", "你好吗", "hello", "…"]) == ["zh", "ja", "en"]


def test_export_then_import_through_the_hub(qtbot, page, tmp_path):
    """界面这一层：Hub 后台导出 → 删掉 → 导入，事件回到页面后列表里又有这一场。"""
    store = page.hub.store
    target = tmp_path / "out.lcsay.zip"
    page.hub.export_sessions([page.sid], str(target), True)
    qtbot.waitUntil(lambda: target.exists() and not page.hub._transferring, timeout=10000)
    store.delete_session(page.sid)
    assert store.sessions() == []
    page.hub.import_package(str(target))
    qtbot.waitUntil(lambda: len(store.sessions()) == 1 and not page.hub._transferring,
                    timeout=10000)
    assert any(line["src"] == "我说的话" for line in store.lines(store.sessions()[0]["id"]))


def test_multi_select_exports_only_the_picked(qtbot, page, monkeypatch):
    store = page.hub.store
    other = store.new_session()
    store.add_line(other, "mic", "另一场")
    page.sessions.render_list()
    sessions = page.sessions
    sessions.set_picking(True)
    assert sessions.picking and not sessions.export_picked.isEnabled()
    sessions.cards[page.sid].clicked.emit()
    assert sessions.picked == {page.sid} and sessions.export_picked.isEnabled()
    assert sessions.cards[page.sid].property("picked") is True
    asked = []
    monkeypatch.setattr("lcsay.ui.pages.history.ask_export",
                        lambda _hub, _parent, sids=None: asked.append(sids))
    sessions.export_picked.click()
    assert asked == [[page.sid]]
    sessions.cards[other].clicked.emit()
    sessions.cards[other].clicked.emit()               # 再点一次取消
    assert sessions.picked == {page.sid}
    sessions.set_picking(False)
    assert not sessions.picked and not sessions.picks.isVisible()
    opened = []
    sessions.opened.connect(lambda sid, _found: opened.append(sid))
    sessions.cards[page.sid].clicked.emit()
    assert opened == [page.sid]


def test_cancel_export_from_the_progress_dialog(qtbot, page, tmp_path):
    target = tmp_path / "never.zip"
    page.hub.cancel_transfer()                         # 先占位，下面 _transfer 会换新的事件
    import threading
    gate = threading.Event()
    real = page.hub.store.lines

    def slow(sid):
        gate.wait(5)
        return real(sid)

    page.hub.store.lines = slow
    page.hub.export_sessions([page.sid], str(target), True)
    qtbot.waitUntil(lambda: page._progress is not None, timeout=5000)
    page._progress.canceled.emit()
    gate.set()
    qtbot.waitUntil(lambda: not page.hub._transferring, timeout=10000)
    assert not target.exists() and page._progress is None


def test_room_names_only_in_the_live_session(page, qtbot, monkeypatch):
    from PySide6.QtCore import QPoint

    from lcsay.vrchat_log import Room

    journal = page.hub.journal
    monkeypatch.setattr(journal.roster, "room", lambda: Room("猫咖", ("A&B", "阿月")))
    picked: list[tuple] = []

    def menu_for(session):
        return page.hub.person_menu(page, session, None, lambda *a: picked.append(a),
                                    QPoint(0, 0))

    def labels(menu):
        return [a.text() for a in menu.actions()]

    assert not any("房间" in t for t in labels(menu_for(page.sid)))      # 不是正在录的那一场
    journal._session = page.sid
    page.ctx.settings.vrchat_roster_enabled = False                       # 默认是开的，这里测没开时
    assert "从 VRChat 房间名单里选…" in labels(menu_for(page.sid))
    page.ctx.settings.vrchat_roster_enabled = True
    menu = menu_for(page.sid)
    assert menu.findChild(type(menu.actions()[0]), "RoomPick") is not None
    popup = page.hub.pick_from_room(page, ["A&B", "阿月"], lambda *a: picked.append(a),
                                    QPoint(0, 0))
    assert popup.visible_labels() == ["A&B", "阿月"]
    popup.edit.setText("阿")
    assert popup.visible_labels() == ["阿月"]
    popup.edit.returnPressed.emit()
    assert picked == [(NEW_PERSON, "阿月")]
    page.hub.store.rename_person(page.pid, "阿月")
    page.hub._choose_name("阿月", lambda *a: picked.append(a))
    assert picked[-1] == (page.pid, "阿月")        # 连名字一起交出去：声音绑在这个名字上
    menu.close()


def test_picking_a_room_name_creates_a_named_person_and_undo_removes_it(page):
    journal = page.hub.journal
    line = journal.store.add_line(page.sid, "speaker", "新来的人")
    done = journal.assign(line, NEW_PERSON, name="阿月")
    assert journal.store.person(done.person)["name"] == "阿月"
    assert journal.undo(done) and journal.store.person(done.person) is None


def test_recording_stays_off_until_the_user_confirms(page, qtbot):
    from lcsay.ui import consent

    ctx = page.ctx
    ctx.settings.history_audio, ctx.settings.record_consent = True, False
    assert not ctx.settings.saves_audio                                     # 确认前不录
    consent.guard(ctx, consent.AUDIO, True)                                 # 没有浮层宿主：关掉
    assert not ctx.settings.history_audio and not ctx.settings.record_consent


def test_switches_already_on_in_the_config_are_not_asked_again():
    old = Settings.from_dict({"history_audio": True, "speaker_id_enabled": True})
    assert old.saves_audio and old.saves_voices
    off = Settings.from_dict({"history_audio": False})
    assert not off.record_consent and not off.voiceprint_consent


def test_consent_dialog_needs_the_checkbox(page, qtbot):
    from PySide6.QtWidgets import QCheckBox

    from lcsay.ui import consent
    from lcsay.ui.dialogs.host import OverlayHost

    ctx = page.ctx
    ctx.host = OverlayHost(page)
    ctx.settings.record_consent, ctx.settings.history_audio = False, True
    consent.guard(ctx, consent.AUDIO, True)
    assert not ctx.settings.history_audio                       # 还没点同意，先拨回去
    yes = ctx.host.card.findChild(QPushButton, "ConsentYes")
    assert not yes.isEnabled()
    ctx.host.card.findChild(QCheckBox, "ConsentCheck").setChecked(True)
    yes.click()
    assert ctx.settings.saves_audio and not ctx.host.active


def test_reidentify_from_the_side_panel_with_progress_and_undo(page, qtbot):
    from PySide6.QtWidgets import QCheckBox

    from lcsay.ui.dialogs.host import OverlayHost

    ctx = page.ctx
    ctx.host = OverlayHost(page)
    ctx.settings.speaker_id_enabled = True
    store = page.hub.store
    store.rename_person(page.pid, "阿月")
    stale = store.new_person(page.sid)
    store.show_person(stale)
    other = store.add_line(page.sid, "speaker", "认错的")
    store.update_line(other, person=stale, how="auto")
    class Models:
        def analyse(self, x, loose=False):
            return Analysis(3.0, "short")

    page.hub.journal._models = Models()
    offered = []
    ctx.offer = lambda text, label, action: offered.append(action)
    page.open_session(page.sid)
    page.chat.panel.again.click()
    assert ctx.host.card.findChild(QCheckBox, "OnlyKnown").isChecked()
    ctx.host.card.findChild(QPushButton, "StartReidentify").click()
    qtbot.waitUntil(lambda: bool(offered), timeout=5000)
    assert store.line(other)["person"] is None and not page.hub._transferring
    offered[0]()
    assert store.line(other)["person"] == stale


def test_model_move_button_moves_and_reports(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QWidget

    from lcsay import speaker_models
    from lcsay.ui.context import AppContext
    from lcsay.ui.widgets.model_files import move_button

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path / "data"))
    (speaker_models.speaker_dir() / "campplus.onnx").write_bytes(b"a" * 10)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory",
                        lambda *a, **k: str(tmp_path / "disk"))
    parent = QWidget()
    qtbot.addWidget(parent)
    flashes, released, done = [], [], []

    class Host:
        def choice(self, title, message, choices, on_done):
            on_done("pick")

    ctx = AppContext.__new__(AppContext)
    ctx.host, ctx.flash = Host(), flashes.append
    button = move_button(ctx, parent, lambda: "speaker", lambda: released.append(1),
                         lambda: done.append(1))
    button.click()
    qtbot.waitUntil(lambda: bool(done), timeout=5000)
    assert (tmp_path / "disk" / "speaker" / "campplus.onnx").is_file()
    assert released and flashes == ["模型位置已更改"]


def test_seek_bar_click_jumps_and_hover_shows_time(page, qtbot):
    from PySide6.QtCore import QPoint, Qt

    page.open_session(page.sid)
    player = page.ctx.engine.player
    page.chat.ears[page.lines[1]].click()
    page.chat.ear_popup.actions()[0].trigger()
    page.chat.ear_popup.close()                         # 真点的时候菜单自己会收
    assert player.playing
    bar = page.bar.progress
    bar.resize(200, bar.height())
    qtbot.mouseMove(bar, QPoint(100, 8))
    assert bar._hover == pytest.approx(0.5, abs=0.02) and bar._tip.text().startswith("0:")
    qtbot.mouseClick(bar, Qt.MouseButton.LeftButton, pos=QPoint(146, 8))
    assert player.position == pytest.approx(player.duration * 0.75, abs=0.05)
    assert bar.value() == pytest.approx(750, abs=15)
    page.bar.stop()


def test_right_click_bubble_copies_text_and_flashes(page, qtbot, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMenu

    shown: list[QMenu] = []
    monkeypatch.setattr(QMenu, "popup", lambda self, at=None, *a: shown.append(self))
    page.open_session(page.sid)
    flashes: list[str] = []
    page.ctx.status.connect(flashes.append)
    frame = page.chat.frames[page.lines[1]]
    frame.customContextMenuRequested.emit(frame.rect().center())
    assert frame.property("copied") == "menu" and shown
    labels = [a.text() for a in shown[0].actions()]
    assert labels[0] == "复制原文"
    shown[0].actions()[0].trigger()
    line = page.hub.store.line(page.lines[1])
    assert QApplication.clipboard().text() == line["src"]
    assert frame.property("copied") == "done" and flashes and flashes[-1].startswith("已复制")
    qtbot.waitUntil(lambda: not frame.property("copied"), timeout=2000)


def test_star_note_and_filters_on_bubbles(page, qtbot, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    page.open_session(page.sid)
    store = page.hub.store
    page.chat.set_star(page.lines[1], True)
    assert store.line(page.lines[1])["star"] == 1
    assert [b.text() for b in page.chat.findChildren(QPushButton)
            if "星标" in b.text() and b is not page.chat.pick_bar.star] \
        == ["★ 星标 · 1"]
    monkeypatch.setattr(QInputDialog, "getMultiLineText",
                        lambda *a, **k: ("记得问他地图名", True))
    page.chat.edit_note(page.lines[2])
    assert store.line(page.lines[2])["note"] == "记得问他地图名"
    assert any("记得问他地图名" in t for t in texts(page.chat))
    page.chat.set_filter("starred")
    assert list(page.chat.bubbles) == [page.lines[1]]
    page.chat.set_filter("noted")
    assert list(page.chat.bubbles) == [page.lines[2]]
    page.chat.set_note(page.lines[2], "")
    assert store.line(page.lines[2])["note"] == ""


def test_shaky_identification_is_flagged_and_filterable(page, qtbot):
    page.open_session(page.sid)
    store = page.hub.store
    store.update_line(page.lines[1], how="auto", score=0.52)
    page.chat.refresh()
    chips = [b.text() for b in page.chat.findChildren(QPushButton)]
    assert "存疑 · 1" in chips
    assert any(lb.text().startswith("存疑 0.52") for lb in page.chat.findChildren(QLabel))
    page.chat.set_filter("shaky")
    assert list(page.chat.bubbles) == [page.lines[1]]
    store.update_line(page.lines[1], how="manual")
    page.chat.set_filter("all")
    qtbot.wait(50)                                      # 旧气泡 deleteLater 要等事件循环
    assert not any(lb.objectName() == "Shaky" for lb in page.chat.findChildren(QLabel))


def test_talk_dialog_and_jump_to_a_line(page, qtbot):
    from lcsay.ui.history.insights import TalkDialog, TimelineWidget

    page.open_session(page.sid)
    store = page.hub.store
    for number, ts in zip(page.lines, (1000.0, 1004.0, 1009.0), strict=True):
        store._run("UPDATE lines SET ts=?, seconds=3 WHERE id=?", (ts, number))
    dialog = TalkDialog(page.hub, page.sid, page)
    qtbot.addWidget(dialog)
    view = dialog.findChild(TimelineWidget)
    assert view is not None and len(view.blocks) >= 3
    picked: list[int] = []
    dialog.jump.connect(picked.append)
    dialog._picked(page.lines[1])
    assert picked == [page.lines[1]]
    page.chat.jump_line(page.lines[1])
    qtbot.wait(50)
    assert page.lines[1] in page.chat.bubbles


def test_voice_dialog_lists_samples_and_removes_suspects(page, qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from lcsay.ui.history.insights import SampleRow, VoiceDialog

    store = page.hub.store
    other = store.new_person(page.sid)
    store.show_person(other)
    for i in range(3):
        store.add_print(page.pid, np.array([1, 0.01 * i, 0, 0], np.float32), seconds=3.0)
    store.add_print(page.pid, np.array([0, 0, 1, 0], np.float32), seconds=3.0)     # 混进来的
    store.add_print(other, np.array([0, 1, 0, 0], np.float32), seconds=3.0)
    dialog = VoiceDialog(page.hub, page.sid, page)
    qtbot.addWidget(dialog)
    assert dialog.tabs.count() == 2
    rows = dialog.findChildren(SampleRow)
    assert len(rows) == len(store.prints(page.pid))        # 默认只看本场出现的人
    before = len(store.prints())
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    bad = [p for p in __import__("lcsay.history_analysis", fromlist=["x"]).voices(
        store.prints())[page.pid].prints if p.flags]
    assert bad
    dialog._drop_many([p.id for p in bad])
    assert len(store.prints()) == before - len(bad)


def test_jump_to_an_early_line_only_draws_its_neighbourhood(page, qtbot):
    store = page.hub.store
    ids = [store.add_line(page.sid, "speaker", f"第{i}句", ts=2000.0 + i, seconds=1.0)
           for i in range(300)]
    page.open_session(page.sid)
    page.chat.jump_line(ids[10])
    qtbot.wait(80)
    assert ids[10] in page.chat.bubbles and len(page.chat.bubbles) <= 45
    assert ids[299] not in page.chat.bubbles and page.chat.tail_cut > 200
    bar = page.chat.scroller.verticalScrollBar()
    bar.setValue(bar.maximum())                         # 滚到底：补新的
    qtbot.waitUntil(lambda: page.chat.tail_cut < 270, timeout=3000)
    assert len(page.chat.bubbles) > 45 or page.chat.tail_cut < 270
    page.chat.set_filter("all")                         # 换筛选回到最新
    assert page.chat.tail_cut == 0 and ids[299] in page.chat.bubbles


def test_voice_dialog_sample_list_scrolls_instead_of_squashing_rows(page, qtbot):
    from PySide6.QtWidgets import QScrollArea

    from lcsay.ui.history.insights import SampleRow, VoiceDialog

    store = page.hub.store
    for i in range(60):
        store.add_print(page.pid, np.array([1, 0.01 * i, 0, 0], np.float32), seconds=3.0)
    dialog = VoiceDialog(page.hub, page.sid, page)
    qtbot.addWidget(dialog)
    dialog.resize(900, 500)
    dialog.show()
    dialog.tabs.setCurrentIndex(1)
    qtbot.wait(80)
    area = dialog.tabs.currentWidget().findChild(QScrollArea)
    rows = dialog.findChildren(SampleRow)
    assert len(rows) >= 60
    assert all(r.height() >= 20 for r in rows[:20])             # 不能被压成一条线
    assert area.verticalScrollBar().maximum() > 0               # 行多了得能滚


def test_group_by_room_keeps_rooms_together():
    from lcsay.ui.history.list_view import group_by_room
    items = [{"id": "e", "started": 99, "world": ""}, {"id": "a", "started": 5, "world": "神社"},
             {"id": "b", "started": 9, "world": "酒吧"}, {"id": "c", "started": 3, "world": "神社"},
             {"id": "d", "started": 1, "world": ""}]
    out = group_by_room(items)
    assert [i["id"] for i in out] == ["b", "a", "c", "e", "d"]   # 没认出房间的最后，新的在前
    assert out[1]["_group"] == out[2]["_group"] and "2" in out[1]["_group"]


def test_list_column_widths_can_be_dragged_and_are_remembered(page, qtbot):
    from lcsay.ui.history.list_view import COLUMNS, ColumnGrip

    page.sessions.views["rows"].click()
    page.resize(1100, 700)
    qtbot.waitUntil(lambda: all(not c.isHidden() for c in page.sessions.rows[1]))
    view = page.sessions
    time_col = 4
    start = view.rows[0][time_col].width()
    assert start == COLUMNS[time_col][1]
    view.set_column_width(time_col, start - 20)          # 表头和每一行一起变窄
    assert all(cells[time_col].minimumWidth() == start - 20 for cells in view.rows)
    assert page.ctx.settings.history_col_widths[time_col] == start - 20
    view.render_list()                                  # 重画之后仍是拖过的宽度
    assert view.column_width(time_col) == start - 20
    grip = next(g for g in view._grips if g.column == time_col and g.sign > 0)
    assert isinstance(grip, ColumnGrip)
    grip.mouseDoubleClickEvent(None)                    # 双击恢复默认
    assert view.column_width(time_col) == COLUMNS[time_col][1]


def test_showing_the_list_again_only_redraws_changed_cards(page, qtbot):
    store = page.hub.store
    other = store.new_session(1000.0)
    store.add_line(other, "mic", "另一场", ts=1001.0, seconds=1.0)
    page.on_shown()
    assert other not in page.sessions.cards             # 不等查库：先留着上次画的
    qtbot.waitUntil(lambda: other in page.sessions.cards, timeout=5000)
    kept, changed = page.sessions.cards[page.sid], page.sessions.cards[other]
    store.add_line(other, "mic", "又一句", ts=1003.0, seconds=1.0)
    page.on_shown()
    qtbot.waitUntil(lambda: page.sessions.cards[other] is not changed, timeout=5000)
    assert page.sessions.cards[page.sid] is kept and kept.isVisible()
    page.on_shown()
    assert not page.sessions._loading                   # 没改动：连查都不查


def test_search_carries_into_the_session(page, qtbot):
    from lcsay.ui.history.common import ElidedLabel

    page.sessions.search.setText("混在")
    page.sessions.render_list()
    hit = page.sessions.cards[page.sid].findChild(ElidedLabel, "SearchHit")
    assert hit is not None and "很多人混在一起" in hit.text() and hit.text().startswith("1 句")
    page.sessions._clicked(page.sid)
    chat, (_mine, _theirs, mixed) = page.chat, page.lines
    assert chat.search.text() == "混在" and list(chat.bubbles) == [mixed]
    around = chat.bubbles[mixed][1].findChild(QPushButton, "Around")
    assert around is not None
    around.click()                                          # 回到当时的对话，前后都看得见
    assert chat.search.text() == "" and len(chat.bubbles) == 3
    assert chat.bubbles[mixed][1].findChild(QPushButton, "Around") is None


def test_search_by_name_opens_normally(page):
    page.hub.store.rename_session(page.sid, "周末聚会")
    page.sessions.search.setText("周末")
    page.sessions.render_list()
    page.sessions._clicked(page.sid)                        # 话里没有这两个字：整场都显示
    assert page.chat.search.text() == "" and len(page.chat.bubbles) == 3


def test_found_words_are_marked_as_plain_text(page):
    page.open_session(page.sid, "对方")
    theirs = page.lines[1]
    label = next(x for x in page.chat.frames[theirs].findChildren(QLabel)
                 if x.property("plain"))
    assert label.property("plain") == "<b>对方</b>的话"
    assert "&lt;b&gt;" in label.text() and "background-color" in label.text()


def test_clearing_the_search_stays_there(page, qtbot):
    store = page.hub.store
    for n in range(80):
        store.add_line(page.sid, "speaker", f"后来说的 {n}")
    page.open_session(page.sid, "混在")
    page.chat.search.clear()
    assert page.lines[2] in page.chat.bubbles               # 不是跳到最后四十句
    assert page.chat.search.text() == ""


def test_snippet_keeps_the_match_in_view():
    from lcsay.ui.history.common import snippet

    assert snippet(["前面有很长很长很长的一段话，然后才是 Mango 汁"], "mango").startswith("…")
    assert "Mango" in snippet(["", "x" * 200 + " Mango 汁"], "mango")
    assert snippet(["没有"], "mango") == "" == snippet(["a.b"], "")
