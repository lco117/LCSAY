from __future__ import annotations

import pytest

from lcsay.settings import Settings
from lcsay.theme import DARK, LIGHT, palette_for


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


def test_canvas_widgets_construct():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("没有可用的 Tk 显示")
    root.withdraw()
    try:
        from lcsay.theme import LevelBar, RoundButton, SegmentedTabs, StatusPill

        clicks: list[int] = []
        btn = RoundButton(root, "开始说话", lambda: clicks.append(1), DARK)
        btn.configure_text("结束")
        btn.set_enabled(False)
        btn.set_enabled(True)
        btn._on_release()
        assert clicks == [1]

        pill = StatusPill(root, DARK, "就绪", "ok")
        pill.configure_pill("录音中 3s", "danger")
        assert pill._text == "录音中 3s"

        bar = LevelBar(root, DARK)
        bar.pack()
        root.update_idletasks()
        bar.set_level(0.6)
        assert bar._level == 0.6000000000000001 or abs(bar._level - 0.6) < 1e-6

        seen: list[int] = []
        tabs = SegmentedTabs(root, ["控制", "识别", "翻译"], DARK, seen.append)
        assert len(tabs.find_all()) > 0        # 首帧就画出来
        tabs.select(2)
        assert seen == [2] and tabs.index == 2
    finally:
        root.destroy()


def test_toggle_switch_flips_variable():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("没有可用的 Tk 显示")
    root.withdraw()
    try:
        from lcsay.theme import ToggleSwitch

        var = tk.BooleanVar(value=False)
        hits: list[bool] = []
        switch = ToggleSwitch(root, "发送到 chatbox", var, DARK,
                              command=lambda: hits.append(var.get()))
        switch.pack()
        root.update_idletasks()
        switch._on_click()
        assert var.get() is True
        assert hits == [True]
        switch._on_click()
        assert var.get() is False
    finally:
        root.destroy()


def test_ui_scaling_follows_real_dpi_and_keeps_96dpi_unchanged():
    from lcsay.theme import BASE_TK_SCALING, ui_scaling

    assert ui_scaling(96) == BASE_TK_SCALING == 1.25     # 96 dpi 下和以前写死的一样
    assert ui_scaling(144) == 1.875                       # 150% 屏等比放大
    assert ui_scaling(192) == 2.5
    for bad in (0, -5, float("nan"), None, "x"):          # 读不到 / 离谱值不能把界面缩没
        assert ui_scaling(bad) == 1.25
    assert ui_scaling(10_000) == ui_scaling(384)          # 封顶
