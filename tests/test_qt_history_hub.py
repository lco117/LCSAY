"""会话历史的动作层（`ui/history/hub.py`）：回放、标记、存文件、导入导出、重认、改名删除。"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lcsay import history_io
from lcsay.history_store import RATE
from lcsay.i18n import current_language, set_language
from lcsay.journal import Journal
from lcsay.settings import Settings
from lcsay.speakers import NEW_PERSON
from lcsay.ui.context import AppContext
from lcsay.ui.history import hub as hub_module
from lcsay.ui.history.hub import Hub
from lcsay.ui.history.page_card import PHOTO_SIDE, photo_jpeg, show_page_card


class Bar:
    def __init__(self):
        self.played: list = []
        self.stopped = 0

    def play(self, items):
        self.played += items

    def stop(self):
        self.stopped += 1


class Host(QWidget):
    """对话框换成：卡片建出来留着、选择题按 `answer` 立刻回答。"""

    def __init__(self):
        super().__init__()
        self.card: QFrame | None = None
        self.answer = True
        self.asked: list = []
        self.closed = 0

    def show_card(self, build, **_kw):
        self.card = QFrame(self)
        build(self.card, QVBoxLayout(self.card))

    def close_card(self):
        self.closed += 1

    def choice(self, title, body, options, on_done=None):
        self.asked.append(title)
        if on_done is not None:
            on_done(self.answer)

    def button(self, text):
        return next(b for b in self.card.findChildren(QPushButton) if b.text() == text)


class InlineThread:
    def __init__(self, target, **_kw):
        self.target = target

    def start(self):
        self.target()


@pytest.fixture
def env(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    monkeypatch.setattr(hub_module, "threading",
                        SimpleNamespace(
        Thread=InlineThread, Event=threading.Event, Lock=threading.Lock))
    settings = Settings(ui_lang="zh", history_audio=True, record_consent=True,
                        voiceprint_consent=True, speaker_id_enabled=True)
    ctx = AppContext(settings)
    journal = Journal(lambda: settings, root=tmp_path / "history")
    ctx.engine = SimpleNamespace(journal=journal)
    ctx.host = host = Host()
    qtbot.addWidget(host)
    flashed: list[str] = []
    offers: list = []
    posted: list = []
    monkeypatch.setattr(ctx, "flash", flashed.append)
    monkeypatch.setattr(ctx, "offer", lambda text, label, action: offers.append((text, action)))
    monkeypatch.setattr(ctx, "schedule_save", lambda: None)
    monkeypatch.setattr(ctx.bridge, "post", lambda name, data=None: posted.append((name, data)))
    store = journal.store
    sid = store.new_session()
    mine = store.add_line(sid, "mic", "我说的话")
    theirs = store.add_line(sid, "speaker", "对方的话")
    for line in (mine, theirs):
        store.save_audio(line, np.zeros(2 * RATE, np.float32))
    pid = store.new_person(sid)
    store.show_person(pid)
    store.update_line(theirs, person=pid, how="auto")
    store.add_print(pid, np.ones(4, np.float32), line=theirs, clip=np.zeros(RATE, np.float32))
    bar = Bar()
    hub = Hub(ctx, bar)
    changed: list[int] = []
    hub.changed.connect(lambda: changed.append(1))
    yield SimpleNamespace(ctx=ctx, hub=hub, bar=bar, host=host, store=store, journal=journal,
                          sid=sid, mine=mine, theirs=theirs, pid=pid, flashed=flashed,
                          offers=offers, posted=posted, changed=changed, tmp=tmp_path)
    journal.close()
    set_language(previous)


def test_look_and_people(env):
    person = env.store.person(env.pid)
    assert env.hub.look(person, "mic")[0] == "我" and env.hub.look(None)[0] == ""
    assert env.hub.look(person)[0]
    assert env.hub.letter(person) == str(person["number"]) and env.hub.letter(None)
    assert [p["id"] for p in env.hub.shown_people(env.sid)] == [env.pid]


def test_playback_loaders(env):
    hub = env.hub
    key, (_label, load) = hub.line_clip({"id": env.mine}, "l")
    assert key == env.mine and len(load()) == 2 * RATE
    hub.play_range(env.mine, 0, 100, "r")
    assert len(env.bar.played[-1][1][1]()) == 100
    hub.play_person(env.pid, "p")
    assert len(env.bar.played[-1][1][1]()) > 0
    hub.play_file("missing.wav", "x", "k")
    assert env.bar.played[-1][1][1]() is None
    hub.play_file("", "x", "k")
    assert env.bar.played[-1][1][1]() is None
    hub.play_person(env.store.new_person(env.sid), "none")
    assert env.flashed[-1] == "没有可以回放的录音"


def test_assign_and_undo(env, monkeypatch):
    done = SimpleNamespace(line=env.theirs, person=env.pid)
    monkeypatch.setattr(env.journal, "assign", lambda *a, **k: done)
    monkeypatch.setattr(env.journal, "undo", lambda _d: True)
    env.hub.assign(env.theirs, env.pid)
    assert env.posted[-1] == ("history_assigned", {"mark": done})
    env.hub.mark_done(done)
    text, undo = env.offers[-1]
    assert "已标为" in text
    undo()
    assert env.posted[-1][1]["ok"]
    env.hub.mark_done(SimpleNamespace(line=1, person=None))
    assert env.offers[-1][0] == "已取消标记"
    env.hub.mark_done(SimpleNamespace(line=0, person=None))
    assert len(env.offers) == 2

    def boom(*_a, **_k):
        raise RuntimeError("model missing")

    monkeypatch.setattr(env.journal, "assign", boom)
    env.hub.assign(1, None)
    assert env.posted[-1][1] == {"error": "model missing"}


def test_transcript_copy_and_save(env, qapp, monkeypatch):
    hub = env.hub
    assert "对方的话" in hub.transcript_text(env.sid)
    assert hub.copy_transcript(env.sid) and "我说的话" in qapp.clipboard().text()
    assert hub.write_transcript(env.sid, str(env.tmp / "a.txt"))
    assert hub.write_transcript(env.sid, str(env.tmp / "a.srt"))
    assert not hub.write_transcript(env.sid, str(env.tmp / "no" / "a.txt"))
    assert "保存失败" in env.flashed[-1]
    empty = env.store.new_session()
    assert not hub.copy_transcript(empty)
    assert not hub.write_transcript(empty, str(env.tmp / "e.txt"))
    target = env.tmp / "picked.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a: (str(target), ""))
    hub.save_transcript(env.sid, env.host)
    assert target.is_file()
    hub.save_transcript("nope", env.host)


def test_export_import(env):
    path = env.tmp / "pack.zip"
    env.hub.export_sessions([env.sid], str(path), True)
    assert path.is_file() and env.posted[-1][1]["state"] == "done"
    assert env.posted[-1][1]["count"] == 1
    env.hub.import_package(str(path))
    assert env.flashed[-1] == "正在导出或导入，请稍等"
    env.hub.transfer_finished()
    env.hub.import_package(str(path))
    assert env.posted[-1][1]["state"] == "done"
    env.hub.transfer_finished()
    env.hub.import_package(str(env.tmp / "missing.zip"))
    assert env.posted[-1][1]["state"] == "error"
    env.hub.cancel_transfer()


def test_export_cancelled(env, monkeypatch):
    def cancelled(*_a, **_k):
        raise history_io.Cancelled

    monkeypatch.setattr(history_io, "export_sessions", cancelled)
    env.hub.export_sessions([env.sid], str(env.tmp / "x.zip"), False)
    assert env.posted[-1][1]["cancelled"]


def test_ask_reidentify_dialog(env, monkeypatch):
    started: list = []
    monkeypatch.setattr(env.hub, "reidentify", lambda sid, new: started.append((sid, new)))
    env.hub.ask_reidentify(env.sid)
    env.host.card.findChild(QCheckBox).setChecked(False)
    env.host.button("开始").click()
    assert started == [(env.sid, True)]
    env.ctx.settings.speaker_id_enabled = False
    env.hub.ask_reidentify(env.sid)
    assert "开启说话人识别" in env.flashed[-1]
    env.ctx.host = None
    env.hub.ask_reidentify(env.sid)


def test_reidentify_flow(env, monkeypatch):
    def run(sid, allow_new, progress, cancel):
        progress(1, 2)
        progress(1, 2)
        return ("report", "snapshot")

    monkeypatch.setattr(env.journal, "reidentify", run)
    env.hub.reidentify(env.sid, True)
    assert env.posted[-1][1]["state"] == "done"
    env.hub.reidentify(env.sid, True)
    assert env.flashed[-1] == "正在忙别的，请稍等"
    env.hub._transferring = False
    monkeypatch.setattr(env.journal, "reidentify", lambda *_a: None)
    env.hub.reidentify(env.sid, True)
    assert env.posted[-1][1]["state"] == "need_model"
    env.hub._transferring = False

    def boom(*_a):
        raise OSError("gone")

    monkeypatch.setattr(env.journal, "reidentify", boom)
    env.hub.reidentify(env.sid, True)
    assert env.posted[-1][1]["state"] == "error"


def test_reidentify_results(env, monkeypatch):
    undone: list = []
    monkeypatch.setattr(env.journal, "undo_reidentify", undone.append)

    def report(**kw):
        base = {"no_reference": False, "cancelled": False, "marked": 2, "unmarked": 1}
        return {"state": "done", "report": SimpleNamespace(**{**base, **kw}), "snapshot": "s"}

    env.hub.reidentify_finished({"state": "need_model"})
    env.hub.reidentify_finished({"state": "error", "error": "x"})
    env.hub.reidentify_finished(report(no_reference=True))
    env.hub.reidentify_finished(report(cancelled=True))
    env.hub.reidentify_finished(report())
    env.offers[-1][1]()
    assert undone == ["s"] and env.flashed[-1] == "已撤销" and len(env.flashed) == 5


def test_person_menu(env):
    chosen: list = []
    menu = env.hub.person_menu(env.host, env.sid, env.pid, lambda *a: chosen.append(a), QPoint())
    for action in menu.actions():
        action.trigger()
    assert (env.pid,) in chosen and (NEW_PERSON,) in chosen and (None,) in chosen
    menu.close()


def test_room_entries(env, monkeypatch, qtbot):
    chosen: list = []

    def open_menu():
        return env.hub.person_menu(env.host, env.journal.session, None,
                                   lambda *a: chosen.append(a), QPoint())

    env.ctx.settings.vrchat_roster_enabled = False          # 默认是开的，这里从没开讲起
    env.journal.line("speaker", "现场的一句", np.zeros(RATE, np.float32))
    if not env.journal.session:
        pytest.skip("会话没有开起来")
    menu = open_menu()
    roster = next(a for a in menu.actions() if "房间名单" in a.text())
    synced: list = []
    monkeypatch.setattr(env.journal.roster, "sync", lambda: synced.append(1))
    env.host.answer = False
    roster.trigger()
    assert not env.ctx.settings.vrchat_roster_enabled
    env.host.answer = True
    roster.trigger()
    assert env.ctx.settings.vrchat_roster_enabled and synced
    menu.close()

    room = SimpleNamespace(players=[])
    monkeypatch.setattr(env.journal.roster, "room", lambda: room)
    menu = open_menu()
    assert any(a.text() == "房间名单里没有别人" for a in menu.actions())
    menu.close()
    room.players = ["Alice", "Bob"]
    menu = open_menu()
    next(a for a in menu.actions() if a.objectName() == "RoomPick").trigger()
    qtbot.wait(20)
    menu.close()
    opened: list = []
    with monkeypatch.context() as patch:        # 只撤这一处，数据目录的隔离不能跟着撤
        patch.setattr(env.hub, "pick_from_room", lambda _p, names, *_a: opened.append(names))
        menu = open_menu()
        pick = next(a for a in menu.actions() if a.objectName() == "RoomPick")
        menu.close()                            # 真点的时候菜单先收起（随后删掉），动作才触发
        pick.trigger()
        qtbot.waitUntil(lambda: opened == [["Alice", "Bob"]])
    popup = env.hub.pick_from_room(env.host, ["Alice"], lambda *a: chosen.append(a), QPoint())
    popup.picked.emit(0)
    assert chosen[-1] == (NEW_PERSON, "Alice")
    env.store.rename_person(env.pid, "Alice")
    env.hub._choose_name("Alice", lambda *a: chosen.append(a))
    assert chosen[-1] == (env.pid, "Alice")
    popup.close()


def test_rename_and_merge(env):
    env.hub.rename(env.pid)
    edit = env.host.card.findChild(QLineEdit)
    edit.setText(" 小明 ")
    env.host.button("确定").click()
    assert env.store.person(env.pid)["name"] == "小明" and env.changed
    other = env.store.new_person(env.sid)
    env.store.show_person(other)
    env.hub.apply_name(other, "小明")
    assert "已合并" in env.flashed[-1]
    env.hub.rename(99999)


def test_more_menu_and_people_actions(env):
    other = env.store.new_person(env.sid)
    env.store.show_person(other)
    menu = env.hub.more_menu(env.host, other, env.sid, QPoint())
    assert any(a.menu() for a in menu.actions())
    menu.close()
    assert env.hub.more_menu(env.host, 99999, env.sid, QPoint()) is None
    env.hub.set_library(env.pid, False)
    assert not env.store.person(env.pid)["library"]
    env.hub.merge(other, env.pid)
    prints = env.store.prints(env.pid)
    env.hub.delete_print(prints[0]["id"])
    env.host.answer = False
    env.hub.delete_person(env.pid)
    assert env.store.person(env.pid)
    env.host.answer = True
    env.hub.delete_person(env.pid)
    assert env.store.person(env.pid) is None


def test_session_actions(env, monkeypatch):
    monkeypatch.setattr(env.store, "world_segments",
                        lambda _sid: [{"world": "Cafe", "start": 0.0, "end": 60.0, "lines": 1}])
    monkeypatch.setattr(hub_module, "segment_label", lambda part: part["world"])
    env.hub.rename_session(env.sid)
    env.host.card.findChild(QComboBox).activated.emit(1)
    env.host.card.findChild(QComboBox).setCurrentIndex(1)
    env.host.card.findChild(QComboBox).activated.emit(1)
    assert env.host.card.findChild(QLineEdit).text() == "Cafe"
    env.host.button("确定").click()
    assert env.store.session(env.sid)["title"] == "Cafe"
    env.hub.rename_session("nope")
    env.hub.set_favorite(env.sid, True)
    assert env.store.session(env.sid)["pinned"]
    after: list = []
    env.hub.delete_session(env.sid, lambda: after.append(1))
    assert env.store.session(env.sid) is None and after and env.bar.stopped
    env.ctx.host = None
    env.hub.confirm("t", "m", "ok", lambda _v: None)
    env.hub.ask_roster()


def test_save_as_web_page(env, monkeypatch):
    env.store.rename_person(env.pid, "小艾")
    card = show_page_card(env.hub, env.sid)
    assert card is not None and not card.shots.isChecked()       # 照片要自己勾才放
    target = env.tmp / "page.html"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a: (str(target), ""))
    card.names.setChecked(False)
    env.host.button("存到…").click()
    text = target.read_text(encoding="utf-8")
    assert "我说的话" in text and "对方的话" in text and "小艾" not in text
    assert env.host.closed and env.posted[-1][1] == {
        "what": "page", "state": "done", "path": str(target)}
    env.hub.transfer_finished()
    card.write(str(target), True, True)
    assert "小艾" in target.read_text(encoding="utf-8")
    env.hub.transfer_finished()
    assert show_page_card(env.hub, env.store.new_session()) is None
    assert "还没有内容" in env.flashed[-1]


def test_buttons_still_work_when_nobody_keeps_the_card(qtbot, env, monkeypatch):
    """菜单里点出来的卡片没有别人留着它：按钮点了要有反应。"""
    import gc

    from PySide6.QtWidgets import QPushButton, QWidget

    from lcsay.ui.dialogs.host import OverlayHost

    window = QWidget()
    qtbot.addWidget(window)
    env.ctx.host = OverlayHost(window)
    asked: list[int] = []
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a: asked.append(1) or ("", ""))
    show_page_card(env.hub, env.sid)
    gc.collect()
    button = next(b for b in env.ctx.host.findChildren(QPushButton) if b.text() == "存到…")
    button.click()
    assert asked == [1]


def test_photo_is_shrunk_to_jpeg(qapp, tmp_path):
    path = tmp_path / "a.png"
    image = QImage(PHOTO_SIDE * 2, PHOTO_SIDE, QImage.Format.Format_RGB32)
    image.fill(0x336699)
    image.save(str(path))
    data = photo_jpeg(path)
    small = QImage.fromData(data)
    assert data[:2] == b"\xff\xd8" and (small.width(), small.height()) == (
        PHOTO_SIDE, PHOTO_SIDE // 2)
    assert photo_jpeg(tmp_path / "gone.png") is None


def test_without_a_journal(env):
    env.ctx.engine = None
    hub = env.hub
    assert hub.store is None and hub.shown_people() == []
    assert hub.transcript_text(env.sid) == "" and not hub.write_transcript(env.sid, "a.txt")
    for call in (lambda: hub.assign(1, 1), lambda: hub.undo(None), lambda: hub.merge(1, 2),
                 lambda: hub.set_library(1, True), lambda: hub.delete_print(1),
                 lambda: hub.apply_title("s", "t"), lambda: hub.set_favorite("s", True),
                 lambda: hub.apply_name(1, "n"), lambda: hub.play_person(1, "p"),
                 lambda: hub._choose_name("n", print), lambda: hub.reidentify("s", True),
                 lambda: hub.undo_reidentify(None), lambda: hub.export_sessions([], "p", False),
                 lambda: hub.import_package("p")):
        call()
    assert not env.changed and not env.posted

    class Broken:
        @property
        def store(self):
            raise RuntimeError("corrupt")

    env.ctx.engine = SimpleNamespace(journal=Broken())
    assert hub.store is None


def test_squeeze_button_compresses_old_recordings(env, qtbot):
    from lcsay import recordings
    from lcsay.ui.history.setup_view import SetupView

    view = SetupView(env.hub)
    qtbot.addWidget(view)
    view.refresh_squeeze()
    assert view.squeeze_btn.isEnabled() and "Opus 24k" in view.squeeze_btn.text()
    env.ctx.settings.history_audio_format = "wav"
    view.refresh_squeeze()
    assert view.squeeze_row.isHidden()                      # 压成 WAV 没有意义
    env.ctx.settings.history_audio_format = "opus-24"
    view.refresh_squeeze()
    view.start_squeeze("opus-24")
    assert not view.squeeze_bar.isHidden() and view.squeeze_btn.isHidden()
    assert env.hub.squeeze("opus-24") is None                # 同时只压一次
    view._pause_clicked()
    assert env.ctx.squeezing.paused and view.pause_btn.text() == "继续"
    again = SetupView(env.hub)                               # 换语言会重建页面：接着显示
    qtbot.addWidget(again)
    assert not again.squeeze_bar.isHidden() and again.pause_btn.text() == "继续"
    view._pause_clicked()
    qtbot.waitUntil(lambda: view.squeeze_bar.isHidden(), timeout=10000)
    assert "2 句" in env.flashed[-1]
    assert not view.squeeze_btn.isEnabled()
    assert all(env.store.line(n)["audio"].endswith(recordings.FORMATS["opus-24"].suffix)
               for n in (env.mine, env.theirs))
