"""调色板、主题设置、样式表与自绘控件。"""

from __future__ import annotations

import pytest

from lcsay.palette import DARK, LIGHT, palette_for
from lcsay.settings import Settings
from lcsay.ui.theme import build_qss, tokens_for
from lcsay.ui.widgets.controls import ToggleSwitch
from lcsay.ui.widgets.indicators import LevelMeter, StatusPill


def test_palette_lookup_and_fallback():
    assert palette_for("dark") is DARK
    assert palette_for("light") is LIGHT
    assert palette_for(None) is DARK
    assert palette_for("没有这个主题") is DARK
    assert palette_for(" LIGHT ") is LIGHT


def test_palettes_are_distinct_and_complete():
    for palette in (DARK, LIGHT):
        assert palette.text != palette.bg
        assert palette.surface != palette.bg
        assert all(value.startswith("#") and len(value) == 7
                   for key, value in palette.__dict__.items()
                   if key not in ("name", "label"))


def test_settings_theme_default_and_normalize():
    assert Settings().theme == "dark"
    bad = Settings.from_dict({"theme": "sunset"})
    assert bad.theme == "dark"
    good = Settings.from_dict({"theme": "light"})
    assert good.theme == "light"


@pytest.mark.parametrize("name", ["dark", "light"])
def test_stylesheet_uses_the_palette(name):
    tokens = tokens_for(name)
    qss = build_qss(tokens)
    for color in (tokens.bg, tokens.surface, tokens.accent, tokens.text):
        assert color in qss


def test_status_pill_and_level_meter(qtbot):
    pill = StatusPill("就绪", "ok")
    meter = LevelMeter()
    qtbot.addWidget(pill)
    qtbot.addWidget(meter)
    narrow = pill.sizeHint().width()
    pill.set_state("录音中 3s 录音中", "danger")
    assert pill.text == "录音中 3s 录音中" and pill.sizeHint().width() > narrow
    meter.set_bands([0.6, 9, -1])                # 超界的夹回 0~1，缺的按静音补
    assert meter._shown[:3] == (0.6, 1.0, 0.0) and len(meter._shown) == 14
    meter.set_bands(None)
    assert 0.0 < meter._shown[0] < 0.6
    pill.grab()
    meter.grab()


def test_toggle_switch_flips(qtbot):
    switch = ToggleSwitch("发送到 chatbox")
    qtbot.addWidget(switch)
    hits: list[bool] = []
    switch.toggled.connect(hits.append)
    switch.click()
    assert switch.isChecked() and hits == [True]
    switch.click()
    assert not switch.isChecked() and hits == [True, False]
