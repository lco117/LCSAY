"""屏幕字幕：挑哪几句、停多久、接手聊天窗口、VR 画面。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.subtitle import APPEND_EVENT, SubtitleController, SubtitleStore, hold_for
from lcsay.ui.subtitle_paint import Entry, SubtitleStyle, height_for
from lcsay.ui.vr.speaker import VrSpeakerPanel


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


class Speaker:
    """扬声器控制器里用到的那几样。"""

    class Signal:
        def connect(self, _slot):
            pass

        disconnect = connect

    pin_requested = listening_changed = Signal()
    on = True

    def active(self):
        return self.on


class Router:
    def __init__(self):
        self.sinks: list = []

    def register(self, _channel, sink):
        self.sinks.append(sink)

    def unregister(self, _channel, sink):
        self.sinks.remove(sink)


class Engine:
    def __init__(self):
        self.router = Router()


@pytest.fixture()
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    made = AppContext(Settings(ui_lang="zh", speaker_view="subtitle", speaker_pin=True))
    made.engine, made.speaker = Engine(), Speaker()
    yield made
    set_language(previous)


def say(store, src, dst=""):
    store.feed.add_source(src)
    if dst:
        store.feed.set_translation(dst, {"src": src})


def test_store_shows_latest_lines_and_lets_them_expire():
    clock = Clock()
    store = SubtitleStore(clock)
    say(store, "one", "一")
    say(store, "two", "二")
    say(store, "three", "三")
    assert [e.text for e in store.entries(False, 2, 6)] == ["二", "三"]
    assert store.entries(True, 1, 6) == [Entry("三", "three")]
    clock.now += 7
    assert store.entries(False, 2, 6) == []


def test_translation_only_waits_before_falling_back_to_the_source():
    clock = Clock()
    store = SubtitleStore(clock)
    say(store, "hello")
    assert store.entries(False, 2, 30) == []                  # 先等译文
    clock.now += 5
    assert [e.text for e in store.entries(False, 2, 30)] == ["hello"]
    store.feed.set_translation("你好", {"src": "hello"})
    assert [e.text for e in store.entries(False, 2, 30)] == ["你好"]


def test_long_text_wraps_taller(qtbot):
    short = height_for([Entry("短")], 600, SubtitleStyle())
    assert height_for([Entry("很长的一句话" * 20)], 600, SubtitleStyle()) > short


def texts(store, lines=3, hold=6):
    return [e.text for e in store.entries(False, lines, hold)]


def test_hold_starts_when_the_translation_arrives_and_lines_leave_in_order():
    clock = Clock()
    store = SubtitleStore(clock)
    say(store, "one")
    say(store, "two", "二")
    clock.now += 10
    assert texts(store) == ["one", "二"]          # 第一句还在等译文，第二句不能先走
    store.feed.set_translation("一", {"src": "one"})
    clock.now += 5
    assert texts(store) == ["一", "二"]           # 从译文出来才开始算
    clock.now += 2
    assert texts(store) == []


def test_a_translation_that_never_comes_does_not_block_forever():
    clock = Clock()
    store = SubtitleStore(clock)
    say(store, "one")
    say(store, "two", "二")
    clock.now += 27
    assert texts(store) == []


def test_longer_sentences_stay_longer():
    assert hold_for("好的", 6) == 6
    assert 6 < hold_for("很长的一句话" * 5, 6) <= 18
    assert hold_for("很长的一句话" * 50, 6) == 18


def test_full_screen_pushes_out_the_oldest():
    store = SubtitleStore(Clock())
    for n in range(17):
        say(store, f"s{n}", f"d{n}")
    assert texts(store, 3) == ["d14", "d15", "d16"]
    assert len(texts(store, 15)) == 15


def test_preview_shows_sample_lines_even_when_not_listening(ctx):
    ctx.speaker.on = False
    ctx.settings.speaker_pin = False
    control = SubtitleController(ctx)
    assert control.window is None
    ctx.settings.subtitle_lines = 5
    ctx.set_speaker_preview(True)
    assert control.window.isVisible() and len(control.window.entries) == 5
    ctx.set_speaker_preview(False)
    assert control.window is None
    control.close()


def test_upgrade_switches_everyone_to_subtitles_once():
    old = Settings.from_dict({"config_version": 6, "speaker_view": "window", "subtitle_lines": 2,
                              "subtitle_locked": True, "partial_translate": True})
    assert (old.speaker_view, old.subtitle_lines, old.subtitle_locked) == ("subtitle", 3, True)
    assert old.speaker_partial_translate
    chosen = Settings.from_dict({"config_version": 7, "speaker_view": "window"})
    assert chosen.speaker_view == "window"


def test_new_subtitle_style_only_replaces_untouched_defaults():
    def look(s):
        return (s.subtitle_font_size, s.subtitle_show_source, s.speaker_show_name,
                s.subtitle_locked)

    old = {"config_version": 7, "subtitle_font_size": 28, "subtitle_show_source": False,
           "speaker_show_name": True, "subtitle_locked": False}
    assert look(Settings.from_dict(old)) == (18, True, False, True) == look(Settings())
    mine = Settings.from_dict({**old, "subtitle_font_size": 32})
    assert look(mine) == (32, False, True, False)
    window = Settings.from_dict({**old, "speaker_view": "window"})
    assert window.speaker_show_name is True     # 聊天窗口的标名不跟着关


def test_controller_draws_click_through_window_only_while_there_is_something(ctx):
    clock = Clock()
    ctx.settings.subtitle_locked = True
    control = SubtitleController(ctx, clock=clock)
    assert len(ctx.engine.router.sinks) == 1
    assert control.window.isVisible()                          # 刚开始听：先亮一下占位
    clock.now += 10
    control.refresh()
    assert not control.window.isVisible()
    ctx.bridge.engine_event.emit("speaker_source", {"text": "hello"})
    ctx.bridge.engine_event.emit(APPEND_EVENT, {"text": "你好", "meta": {"src": "hello"}})
    assert control.window.isVisible() and control.window.entries[0].text == "你好"
    assert control.window.windowFlags() & Qt.WindowType.WindowTransparentForInput
    clock.now += 100
    control.refresh()
    assert not control.window.isVisible()
    ctx.settings.speaker_view = "window"
    control.sync()
    assert control.window is None and not ctx.engine.router.sinks
    control.close()


def test_unlocked_window_takes_the_mouse_and_remembers_where_it_was_put(ctx):
    ctx.settings.subtitle_locked = False
    control = SubtitleController(ctx)
    window = control.window
    assert window is not None and window.isVisible()
    assert not window.windowFlags() & Qt.WindowType.WindowTransparentForInput
    control._moved(control.default_anchor())
    assert ctx.settings.subtitle_placed and control.anchor() == control.default_anchor()
    control.reset_position()
    assert not ctx.settings.subtitle_placed
    control.close()


def test_vr_panel_uses_the_subtitle_style(ctx):
    ctx.settings.vr_speaker_mode = "head"
    clock = Clock()
    panel = VrSpeakerPanel(ctx, lambda *_a: None, clock=clock)
    panel.apply()
    assert panel.board is not None and panel.window is None
    assert panel.width > ctx.settings.vr_speaker_width
    ctx.bridge.engine_event.emit("speaker_source", {"text": "hello"})
    panel.board.feed.set_translation("你好", {"src": "hello"})
    panel._update_entries(False)
    image = panel.image()
    assert any(image.pixelColor(x, image.height() - 30).alpha() for x in range(image.width()))
    # 只传有字幕的那一块（激光按整张图判定）：短短一句远小于整张画布，且位置跟着挪到底部
    assert panel.shown_width < panel.width / 2
    assert image.height() < panel._canvas_height()          # 画布逻辑高 × 2 倍图，一句远不到一半
    right, up, _ = panel._crop
    assert right == pytest.approx(0, abs=0.01) and up < 0
    ctx.settings.speaker_view = "window"
    panel.apply()
    assert panel.board is None and panel.window is not None
    panel.close()
