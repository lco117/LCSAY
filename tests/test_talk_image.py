"""把一段对话做成图片：选了哪几句就放哪几句，露不露名字、放不放照片，都照弹窗里的开关来。"""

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
from lcsay.ui.history.talk_image import TalkPanel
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

    def build(*picked: int) -> TalkPanel:
        panel = TalkPanel(hub, sid, [numbers[i] for i in picked])
        qtbot.addWidget(panel)
        return panel

    build.start, build.root = start, tmp_path / "VRChat"
    yield build
    journal.close()
    set_language(previous)


def test_only_the_picked_lines_go_in(made):
    one = made(5)
    assert [t.src for t in one.talks()] == ["第5句"] and one.image.width() == WIDTH
    some = made(7, 2, 3)                                    # 按说的先后排，不看点的先后
    assert [t.src for t in some.talks()] == ["第2句", "第3句", "第7句"]
    assert some.image.height() > one.image.height()


def test_the_watermark_can_be_turned_off(made):
    panel = made(5)
    assert panel.switches["mark"].isChecked()
    marked = panel.image.copy()
    panel.switches["mark"].setChecked(False)
    assert panel.image.height() < marked.height()
    below = marked.copy(0, panel.image.height() - 40, WIDTH,
                        marked.height() - panel.image.height() + 40)
    colors = {below.pixelColor(x, y).name() for x in range(0, 500, 3)
              for y in range(0, below.height(), 3)}
    assert colors & {"#4da3ff", "#2f7fe0"} and len(colors) > 3       # 图标和蓝白字真的画上了


def test_it_says_when_some_lines_have_no_translation(made):
    panel = made(4, 5)
    assert panel.no_dst.isHidden()
    store = panel.hub.store
    src = panel.lines[0]["src"]
    store._run("UPDATE lines SET dst=? WHERE id=?", (f"{src[:1]} {src[1:]}", panel.lines[0]["id"]))
    panel = made(4, 5)
    assert not panel.no_dst.isHidden() and "1" in panel.no_dst.text()


def test_names_and_place_can_be_hidden(made):
    panel = made(4, 5, 6, 7)
    assert {t.name for t in panel.talks() if not t.mine} == {"Momo"}
    assert "A" not in {t.letter for t in panel.talks()}
    assert time.strftime("%Y-%m-%d") in panel.place()
    named = panel.image.height()
    panel.switches["names"].setChecked(False)
    theirs = [t for t in panel.talks() if not t.mine]
    assert {t.letter for t in theirs} == {"A"}               # 看得出是同一个人，看不出是谁
    assert panel.image.height() < named
    panel.switches["place"].setChecked(False)
    assert panel.place() == ""


def test_translation_can_be_left_out(made):
    panel = made(5)
    assert panel.talks()[0].dst == "line 5"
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
