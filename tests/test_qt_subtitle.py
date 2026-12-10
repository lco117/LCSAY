"""屏幕字幕：挑哪几句、停多久、接手聊天窗口、VR 画面。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.subtitle import APPEND_EVENT, Entry, SubtitleController, SubtitleStore, height_for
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
    short = height_for([Entry("短")], 600, 28)
    assert height_for([Entry("很长的一句话" * 20)], 600, 28) > short


def test_controller_draws_click_through_window_only_while_there_is_something(ctx):
    clock = Clock()
    control = SubtitleController(ctx, clock=clock)
    assert control.window is None and len(ctx.engine.router.sinks) == 1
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
    ctx.settings.speaker_view = "window"
    panel.apply()
    assert panel.board is None and panel.window is not None
    panel.close()
