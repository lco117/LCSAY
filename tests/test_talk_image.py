"""把一段对话做成图片：带几句、露不露名字、放不放照片，都照弹窗里的开关来。"""

from __future__ import annotations

import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from lcsay.i18n import current_language, set_language
from lcsay.journal import Journal
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.history.hub import Hub
from lcsay.ui.history.player import PlayerBar
from lcsay.ui.history.talk_image import AFTER, BEFORE, TalkPanel
from lcsay.ui.talk_card import WIDTH, Talk, render
from lcsay.ui.theme import tokens_for
from lcsay.vrchat_photos import PhotoBook


@pytest.fixture
def made(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    settings = Settings(ui_lang="zh", history_photos=True)
    ctx = AppContext(settings)
    journal = Journal(lambda: settings, root=tmp_path / "history")
    ctx.engine = type("Engine", (), {"journal": journal, "player": None})()
    bar = PlayerBar(ctx)
    qtbot.addWidget(bar)
    hub = Hub(ctx, bar)
    hub.book = PhotoBook(tmp_path / "VRChat")
    store, start = journal.store, time.time() - 1000
    sid = store.new_session(start)
    pid = store.new_person(sid)
    store.show_person(pid)
    store.rename_person(pid, "Momo")
    numbers = []
    for n in range(10):
        number = store.add_line(sid, "speaker" if n % 2 else "mic", f"第{n}句", ts=start + n * 10)
        store.add_translation(number, f"line {n}")
        if n % 2:
            store.update_line(number, person=pid, how="hand")
        numbers.append(number)

    def build(index: int) -> TalkPanel:
        panel = TalkPanel(hub, sid, numbers[index])
        qtbot.addWidget(panel)
        return panel

    build.start, build.root = start, tmp_path / "VRChat"
    yield build
    journal.close()
    set_language(previous)


def test_takes_a_few_lines_around_the_picked_one(made):
    panel = made(5)
    assert [t.src for t in panel.talks()] == [f"第{n}句" for n in range(5 - BEFORE, 6 + AFTER)]
    tall = panel.image.height()
    panel.before.setValue(0)
    panel.after.setValue(0)
    assert [t.src for t in panel.talks()] == ["第5句"] and panel.image.height() < tall
    assert panel.image.width() == WIDTH


def test_stops_at_both_ends_of_the_session(made):
    first, last = made(0), made(9)
    assert first.before.maximum() == 0 and first.talks()[0].src == "第0句"
    assert last.after.maximum() == 0 and last.talks()[-1].src == "第9句"


def test_names_stay_out_until_asked(made):
    panel = made(5)
    theirs = [t for t in panel.talks() if not t.mine]
    assert {t.letter for t in theirs} == {"A"}               # 看得出是同一个人，看不出是谁
    plain = panel.image.height()
    panel.switches["names"].setChecked(True)
    assert {t.name for t in panel.talks() if not t.mine} == {"Momo"}
    assert "A" not in {t.letter for t in panel.talks()} and panel.image.height() > plain
    assert panel.place() == ""
    panel.switches["place"].setChecked(True)
    assert time.strftime("%Y-%m-%d") in panel.place()


def test_translation_can_be_left_out(made):
    panel = made(5)
    assert panel.talks()[0].dst == "line 3"
    panel.switches["dst"].setChecked(False)
    assert not any(t.dst for t in panel.talks())


def test_photo_taken_around_then(made):
    assert not made(5).switches["photo"].isEnabled()         # 附近没拍过：开关是灰的
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(made.start + 50))
    made.root.mkdir()
    image = QImage(192, 108, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.darkCyan)
    assert image.save(str(made.root / f"VRChat_{stamp}.000_192x108.png"))
    panel = made(5)
    assert panel.switches["photo"].isEnabled() and panel.photo() is None       # 默认不放
    without = panel.image.height()
    panel.switches["photo"].setChecked(True)
    assert panel.photo() is not None and panel.image.height() > without + 400


def test_saves_a_png(made, tmp_path):
    panel = made(5)
    assert panel.file_name().startswith("LCSAY-") and panel.write(str(tmp_path / "talk"))
    assert not QImage(str(tmp_path / "talk.png")).isNull()


def test_long_text_wraps_inside_the_bubble(qtbot):
    short = render([Talk("a", False, "", "A", "#fff", "好")], tokens_for("dark"))
    long = render([Talk("a", False, "", "A", "#fff", "好" * 200, "word " * 80)], tokens_for("dark"))
    assert long.width() == short.width() == WIDTH and long.height() > short.height() + 300
