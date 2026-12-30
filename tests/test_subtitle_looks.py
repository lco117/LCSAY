"""屏幕字幕的现成样式：换哪些、不动哪些，浅色底上名字看不看得清。"""

from __future__ import annotations

import pytest

from lcsay.palette import luminance, readable
from lcsay.settings import Settings
from lcsay.speakers import COLORS
from lcsay.subtitle_looks import LOOK_KEYS, LOOKS, current
from lcsay.ui.subtitle_paint import Entry, SubtitleStyle, _blocks


def contrast(a: str, b: str) -> float:
    light, dark = sorted((luminance(a) + 0.05, luminance(b) + 0.05), reverse=True)
    return light / dark


def test_every_look_survives_being_saved():
    for look in LOOKS:
        settings = Settings()
        settings.assign(look.values)
        settings.normalize()
        assert current(settings) == look.id
    assert LOOKS[0].id == "default" and current(Settings()) == "default"


def test_every_look_with_a_box_is_readable():
    for look in LOOKS:
        style = look.values
        if style["subtitle_background"] == "box" and look.id != "default":
            for part in ("text", "source"):
                assert contrast(style[f"subtitle_{part}_color"], style["subtitle_bg_color"]) >= 4.0


def test_touching_one_thing_is_no_longer_a_look():
    settings = Settings()
    settings.subtitle_outline = 1
    assert current(settings) == ""
    settings = Settings(subtitle_font_size=40, subtitle_lines=5)       # 不归样式管的随便改
    assert current(settings) == "default"


@pytest.mark.parametrize("ground", ["#ffffff", "#ffe3ee", "#ffff88"])
def test_speaker_colors_are_darkened_until_readable(ground):
    for color in COLORS:
        assert contrast(readable(color, ground), ground) >= 4.0
    assert readable("#101010", ground) == "#101010"


def test_names_are_darkened_only_on_a_light_box(qtbot):
    def name_color(**style) -> str:
        entry = Entry("你好", speaker="Alice", color=COLORS[5])
        return _blocks([entry], 600, SubtitleStyle(**style))[0].head[0][1]

    assert name_color() == COLORS[5] == name_color(background="clear", outline=0)
    assert name_color(bg_color="#ffffff", outline=5) == COLORS[5]       # 有深色描边托着
    assert name_color(bg_color="#ffffff", bg_opacity=0.9, outline=0) != COLORS[5]


def test_panel_applies_a_look_and_cancel_puts_it_back(qtbot, tmp_path, monkeypatch):
    from lcsay.ui.context import AppContext
    from lcsay.ui.subtitle_panel import SubtitlePanel

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ctx = AppContext(Settings(subtitle_font_size=30))
    changed: list[str] = []
    ctx.settings_changed.connect(changed.append)
    panel = SubtitlePanel(ctx)
    qtbot.addWidget(panel)
    panel.looks.buttons["sakura"].click()
    assert current(ctx.settings) == "sakura" and ctx.settings.subtitle_font_size == 30
    assert set(changed) <= set(LOOK_KEYS) and "subtitle_bg_color" in changed
    assert panel.looks.buttons["sakura"].isChecked()
    assert not panel.looks.buttons["default"].isChecked()
    panel.looks.buttons["sakura"].click()                        # 再点一次：还是选中的
    assert panel.looks.buttons["sakura"].isChecked()
    panel._cancel()
    assert current(ctx.settings) == "default"
