"""悬浮条：尺寸与样式、鼠标穿透、一行放字、按状态显隐、右键关闭后输出页开关跟着变。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontMetricsF

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.overlay_bar import SIZES, OverlayBar, OverlayDriver, fit_caption
from lcsay.ui.theme import tokens_for


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh"))
    ensure_controllers(context)
    yield context
    set_language(previous)


@pytest.fixture
def bar(qapp):
    widget = OverlayBar(tokens_for("dark"), size="medium")
    yield widget
    widget.close()


def test_sizes_are_ordered():
    assert SIZES["small"]["w"] < SIZES["medium"]["w"] < SIZES["large"]["w"]
    assert SIZES["small"]["h"] < SIZES["medium"]["h"] < SIZES["large"]["h"]


def test_unknown_size_falls_back(qapp):
    widget = OverlayBar(tokens_for("dark"), size="huge")
    assert widget.size == "medium"
    widget.close()


def test_configure_style_switches_size_and_theme(bar):
    light = tokens_for("light")
    assert bar.width == SIZES["medium"]["w"]
    bar.configure_style(tokens=light, size="small", opacity=0.6, gap=40)
    assert bar.size == "small" and bar.width == SIZES["small"]["w"]
    assert bar.capsule.width() == SIZES["small"]["w"]
    assert bar.tokens is light and bar.gap == 40
    assert abs(bar.opacity - 0.6) < 1e-6


def test_bar_passes_mouse_through_but_grip_does_not(bar):
    flag = Qt.WindowType.WindowTransparentForInput
    assert bar.capsule.windowFlags() & flag == flag
    assert bar.grip.windowFlags() & flag != flag


def test_bar_spectrum_rises_at_once_and_falls_slowly(bar):
    bar.show("监听中")
    bar.set_audio(0.5, [0.0, 0.9])
    assert bar._level == 0.5 and bar._bands[:3] == (0.0, 0.9, 0.0)
    bar.set_audio(0.0, None)                     # 停了：柱子慢慢落，不是一下清零
    assert 0.0 < bar._bands[1] < 0.9
    bar.capsule.grab()
    bar.hide()
    assert max(bar._bands) == 0.0


def test_hide_clears_caption(bar):
    bar.show("监听中")
    bar.set_caption("今日はいい天気", "ですね")
    bar.capsule.grab()
    bar.hide()
    assert bar.visible is False and bar._caption == ("", "")


def test_fit_caption_drops_guess_then_head(qapp):
    metrics = QFontMetricsF(QFont())
    shown, guess = fit_caption(metrics, "abc", "defgh", 1e6)
    assert (shown, guess) == ("abc", "defgh")
    width = metrics.horizontalAdvance("abcde")
    shown, guess = fit_caption(metrics, "abc", "defgh", width)
    assert shown == "abc" and "defgh".startswith(guess) and len(guess) < 5
    shown, guess = fit_caption(metrics, "a" * 200, "", metrics.horizontalAdvance("a" * 10))
    assert shown.startswith("…") and guess == ""


def test_driver_shows_while_recording_and_hides_after_hold(qtbot, ctx, monkeypatch):
    import lcsay.ui.overlay_bar as mod

    clock = [100.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])
    driver = OverlayDriver(ctx, on_open_settings=lambda: None)
    try:
        driver.on_state({"phase": "recording", "recording_s": 1.0, "level": 0.4})
        assert driver.bar.visible
        driver.bar.capsule.grab()                       # 画一遍不抛异常
        driver.on_state({"phase": "ready"})
        assert driver.bar.visible                       # 句间先留着，不闪
        clock[0] += 1.0
        driver.on_state({"phase": "ready"})
        assert not driver.bar.visible
        ctx.settings.overlay_enabled = False
        driver.on_state({"phase": "recording", "recording_s": 1.0, "level": 0.4})
        assert not driver.bar.visible
    finally:
        driver.close()


def test_menu_disable_syncs_output_switch(qtbot, ctx):
    from lcsay.ui.pages import PAGES, page_index
    from lcsay.ui.pages.output import OutputPage

    page = OutputPage(ctx, PAGES[page_index("output")])
    qtbot.addWidget(page)
    driver = OverlayDriver(ctx, on_open_settings=lambda: None)
    try:
        switch = next(form.widgets["overlay_enabled"] for form in page.forms
                      if "overlay_enabled" in form.widgets)
        assert switch.isChecked()
        driver.bar._disable()
        assert ctx.settings.overlay_enabled is False
        assert not switch.isChecked()
    finally:
        driver.close()


def test_bar_leaves_after_a_long_silence_and_returns_with_new_text(qtbot, ctx, monkeypatch):
    import lcsay.ui.overlay_bar as mod

    clock = [100.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])
    recording = {"phase": "recording", "recording_s": 1.0, "level": 0.0}
    driver = OverlayDriver(ctx, on_open_settings=lambda: None)

    def after(seconds: float) -> bool:
        clock[0] += seconds
        driver.on_state(recording)
        return driver.bar.visible

    try:
        assert after(0) and after(9999)                  # 默认关：一直在
        ctx.settings.overlay_autohide, ctx.settings.overlay_autohide_s = True, 30
        assert after(29)                                 # 刚打开，从打开那一刻起算
        assert not after(2)                              # 录音还在继续，也收
        driver._on_event("caption", {"stable": "", "tentative": ""})
        assert not after(0.1)                            # 没认出字不算
        driver._on_event("caption", {"stable": "", "tentative": "你好"})
        assert after(0.1) and driver.bar._caption == ("", "你好")
        assert not after(31)
        driver._on_event("published", {"src": "a", "dst": "b", "channel": "speaker"})
        assert not after(0.1)                            # 别人说的不算
        driver._on_event("published", {"src": "a", "dst": "b"})
        assert after(0.1)
        assert not after(31)
        driver.on_state({"phase": "ready"})
        assert after(0.1)                                # 重新开始录音
    finally:
        driver.close()


def test_noise_that_repeats_the_same_words_does_not_keep_the_bar_up(qtbot, ctx, monkeypatch):
    """旁边有杂音时，同一段话每秒会被重新认出来两三次：不算又说话了，到点照样收，也不会又冒出来。"""
    import lcsay.ui.overlay_bar as mod

    clock = [100.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])
    ctx.settings.overlay_autohide, ctx.settings.overlay_autohide_s = True, 30
    driver = OverlayDriver(ctx, on_open_settings=lambda: None)

    def hear(text: str, seconds: float = 0.0) -> bool:
        clock[0] += seconds
        driver._on_event("caption", {"stable": "", "tentative": text})
        driver.on_state({"phase": "recording", "recording_s": 1.0, "level": 0.2})
        return driver.bar.visible

    try:
        driver.on_state({"phase": "recording", "recording_s": 0.0, "level": 0.0})
        assert hear("你好") and hear("你好", 20) and hear("你好。", 9)
        assert not hear("你好", 2)                        # 标点来回变也不算新的字
        assert not hear("你好。", 1) and not hear("你", 1) and not hear("你好", 1)
        assert hear("你好呀", 1)
        assert driver.bar._caption == ("", "你好呀")
        driver._on_event("caption", {"stable": "你好呀", "tentative": "", "final": True})
        assert not hear("", 31)
        assert hear("你好呀")                             # 说完之后又说了一遍同样的话：是新的
    finally:
        driver.close()


def test_bar_shows_while_the_model_loads(qtbot, ctx, monkeypatch):
    """加载模型时也出现：黄点；好了绿点停一下就收，失败是红点。"""
    import lcsay.ui.overlay_bar as mod

    clock = [100.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])
    driver = OverlayDriver(ctx, on_open_settings=lambda: None)
    bar = driver.bar

    def after(seconds: float, phase: str) -> tuple[bool, str, str]:
        clock[0] += seconds
        driver.on_state({"phase": phase})
        return bar.visible, bar._status, bar._dot

    try:
        ctx.models.loading = True                        # 引擎还没动，界面已经开始加载
        assert after(0, "idle") == (True, "加载模型…", "warn")
        assert after(60, "loading") == (True, "加载模型…", "warn")
        image = bar.capsule.grab().toImage()
        spec = SIZES[bar.size]
        dot = image.pixelColor(int((spec["pad"] + 3) * image.devicePixelRatio()),
                               image.height() // 2)
        assert dot.name() == bar.tokens.warn
        ctx.models.loading = False
        assert after(0.1, "ready") == (True, "就绪", "ok")
        assert not after(3, "ready")[0]

        assert after(0, "loading")[0]
        assert after(0.1, "error") == (True, "加载失败", "danger")
        assert after(3, "error")[0]
        assert not after(4, "error")[0]

        assert after(0, "loading")[0]
        bar.hide()                                       # 点了「隐藏这一条」
        assert not after(1, "loading")[0] and not after(1, "ready")[0]

        assert after(0, "loading")[0]
        assert after(0.1, "recording")[2] == ""          # 一开口就换回录音的样子
        ctx.settings.overlay_enabled = False
        assert not after(0, "loading")[0]
    finally:
        driver.close()
