"""悬浮条：一行放字、按状态显隐、右键关闭后输出页开关跟着变。"""

from __future__ import annotations

import pytest
from PySide6.QtGui import QFont, QFontMetricsF

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.overlay_bar import OverlayDriver, fit_caption


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh"))
    ensure_controllers(context)
    yield context
    set_language(previous)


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
