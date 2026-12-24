"""屏幕字幕窗与底部悬浮条：拖动、工具条、锁定、历史几条、状态驱动。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QEnterEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QMenu

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui import overlay_bar, subtitle
from lcsay.ui.context import AppContext
from lcsay.ui.theme import tokens_for


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(ui_lang="zh", speaker_view="subtitle", speaker_pin=True))
    sinks: list = []
    context.engine = SimpleNamespace(router=SimpleNamespace(
        register=lambda _c, s: sinks.append(s), unregister=lambda _c, s: sinks.remove(s)))
    closed: list = []
    signal = SimpleNamespace(connect=lambda _s: None, disconnect=lambda _s: None)
    context.speaker = SimpleNamespace(active=lambda: True, close_window=lambda: closed.append(1),
                                      pin_requested=signal, listening_changed=signal)
    context.sinks, context.closed = sinks, closed
    yield context
    context._save_timer.stop()
    set_language(previous)


def mouse(widget, kind, x, y):
    point = QPointF(x, y)
    QApplication.sendEvent(widget, QMouseEvent(
        kind, point, widget.mapToGlobal(point), Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))


def test_subtitle_window_and_toolbar(qtbot, ctx):
    now = [100.0]
    ctx.settings.subtitle_locked = False
    control = subtitle.SubtitleController(ctx, clock=lambda: now[0])
    control.sync()
    assert ctx.sinks
    control._on_listening(True)
    control._on_text("译", {})
    control._on_event("speaker_source", {"text": "原", "line": 1})
    control._on_event("nothing", {})
    control.refresh()
    window = control.window
    assert window is not None
    window.light("mine", "mic", True)
    window.light("follow", "follow", True)
    window.enterEvent(QEnterEvent(QPointF(5, 5), QPointF(5, 5), QPointF(5, 5)))
    window.grab()
    assert window.hovered
    mouse(window, QEvent.Type.MouseButtonPress, 10, 10)
    mouse(window, QEvent.Type.MouseMove, 60, 30)
    window._unhover()
    mouse(window, QEvent.Type.MouseButtonRelease, 60, 30)
    assert ctx.settings.subtitle_placed
    control.anchor()
    window.leaveEvent(QEvent(QEvent.Type.Leave))
    window._unhover()
    settings: list = []
    control.settings_requested.connect(lambda: settings.append(1))
    for name in ("settings", "mine", "mine"):
        control._do(name)
    control._action("close")
    qtbot.wait(20)
    assert settings and ctx.closed
    control._do("lock")
    assert ctx.settings.subtitle_locked
    control.refresh()
    assert control.window.locked
    control.window.grab()
    ctx.settings.subtitle_align = "left"
    control.reset_position()
    long = "很长很长的一句话" * 400
    control.window.render_entries([subtitle.Entry(long)] * 3,
                                  subtitle.SubtitleStyle.from_settings(ctx.settings), 30)
    ctx.speaker_preview = True
    control._on_setting("speaker_preview")
    control._on_setting("subtitle_width")
    control.refresh()
    ctx.speaker_preview = False
    control._on_setting("speaker_preview")
    ctx.speaker.active = lambda: False
    control.refresh()
    control._on_listening(False)
    ctx.settings.speaker_pin = False
    control.sync()
    assert control.window is None and not ctx.sinks
    control._on_event("speaker_source", {})
    control.close()


def test_overlay_bar_interactions(qtbot, ctx, monkeypatch):
    shown: list = []
    class Menu(QMenu):                              # 不真弹：exec 会停住等人点
        def exec(self, *_a):
            shown.append([a.text() for a in self.actions() if a.text()])

    monkeypatch.setattr(overlay_bar, "QMenu", Menu)
    disabled: list = []
    bar = overlay_bar.OverlayBar(tokens_for("light"), size="nosuch",
                                 on_open_settings=lambda: None,
                                 on_disable=lambda: disabled.append(1))
    bar.show("监听中")
    bar.show("识别中")
    mouse(bar.grip, QEvent.Type.MouseButtonPress, 3, 3)
    bar.popup_menu()
    assert shown and len(shown[0]) == 3
    bar.grip.grab()
    bar.set_audio(0.9, [0.5] * 14)
    bar.set_caption("稳定", "尾巴")
    bar.capsule.grab()
    bar.set_caption("x", "")
    bar.set_caption("", "")
    bar.configure_style(tokens_for("dark"), "large", 0.5, 10)
    bar.configure_history(True, 3, 30)
    bar.add_history("原文", "译文")
    bar.add_history("只有原文", "")
    bar.history_win.grab()
    bar._history_tick(10**9)
    bar._disable()
    bar.set_caption("又来", "")
    bar.hide()
    assert disabled
    bar.close()


def test_bars_keep_showing_what_i_say_while_translating_live(qtbot, ctx):
    """边说边翻时，条上一直是我在说的话，不换成半句译文。桌面和 VR 一样。"""
    from lcsay.ui.vr.bar import VrBar

    ctx.settings.overlay_enabled = ctx.settings.vr_enabled = ctx.settings.vr_bar_enabled = True
    driver, vr = overlay_bar.OverlayDriver(ctx, lambda: None), VrBar(ctx)
    for name, data in (("caption", {"stable": "今天", "tentative": "天"}),
                       ("partial_translation", {"channel": "mic", "src": "今天", "dst": "Today"}),
                       ("caption", {"stable": "今天天气", "tentative": "不"})):
        driver._on_event(name, data)
        vr._on_event(name, data)
        assert "Today" not in driver.bar._caption + vr._caption
    assert driver.bar._caption == vr._caption == ("今天天气", "不")
    driver.close()


def test_overlay_driver(qtbot, ctx, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(overlay_bar, "time", SimpleNamespace(monotonic=lambda: now[0]))
    ctx.settings.overlay_enabled = True
    driver = overlay_bar.OverlayDriver(ctx, lambda: None)
    driver.on_state({"phase": "recording", "level": 0.5, "spectrum": [0.2] * 14})
    driver.on_state({"phase": "finalizing"})
    for name, data in (("caption", {"stable": "a", "final": True}),
                       ("published", {"src": "s", "dst": "d"}),
                       ("partial_translation", {"channel": "mic", "dst": "半"}),
                       ("overlay_note", {"text": "提示"})):
        driver._on_event(name, data)
    driver.on_state({"phase": "idle"})
    now[0] += 100
    driver.on_state({"phase": "idle"})
    driver.on_state({"phase": "idle"})
    now[0] += 100
    driver.on_state({"phase": "idle"})
    ctx.settings.overlay_theme = "dark"
    driver._on_theme(ctx.tokens)
    driver.on_state({"phase": "recording"})
    driver._disable()
    assert not ctx.settings.overlay_enabled
    driver.apply_style()
    driver.on_state({"phase": "idle"})
    driver.close()
    driver.close()
    driver.on_state({})
    driver._on_event("caption", {})
    driver.apply_style()
