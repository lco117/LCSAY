"""第一次启动时按屏幕选界面缩放；存过设置的人不受影响。"""

from __future__ import annotations

import pytest

from lcsay import screen_scale
from lcsay import settings as settings_mod
from lcsay.settings import Settings


@pytest.mark.parametrize("width, height, dpi, expected", [
    (2560, 1440, 96, 1.25),         # 2K 屏配 100%
    (3840, 2160, 144, 1.25),        # 4K 屏配 150%
    (3840, 2160, 192, 1.0),         # 4K 屏配 200%：Windows 已经放大够了
    (1920, 1080, 96, 1.0),
    (1920, 1200, 120, 1.0),         # 笔记本 125%
    (1440, 2560, 96, 1.0),          # 竖屏：放大后宽度不够
    (0, 0, 0, 1.0)])
def test_pick(width, height, dpi, expected):
    assert screen_scale.pick(width, height, dpi) == expected


def test_suggested_falls_back(monkeypatch):
    def broken():
        raise OSError("no monitor")

    monkeypatch.setattr(screen_scale.sys, "platform", "win32")
    monkeypatch.setattr(screen_scale, "primary_screen", broken)
    assert screen_scale.suggested() == 1.0
    monkeypatch.setattr(screen_scale, "primary_screen", lambda: (2560, 1440, 96))
    assert screen_scale.suggested() == 1.25
    monkeypatch.setattr(screen_scale.sys, "platform", "linux")
    assert screen_scale.suggested() == 1.0


def test_only_fresh_installs_follow_the_screen(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(screen_scale, "suggested", lambda: 1.25)
    assert settings_mod.read_ui_scale() == Settings.load().ui_scale == 1.25
    settings_mod.config_path().write_text("{}", encoding="utf-8")       # 老用户
    assert settings_mod.read_ui_scale() == Settings.load().ui_scale == 1.0


def test_zoom_steps_land_on_whole_tens(qapp):
    from PySide6.QtWidgets import QWidget

    from lcsay.ui.widgets.appearance import ZoomControl

    parent = QWidget()
    zoom = ZoomControl(1.25, 1.25, parent)
    seen: list[float] = []
    zoom.changed.connect(seen.append)
    for button in (zoom.minus, zoom.minus, zoom.minus, zoom.plus, zoom.plus):
        button.click()
    assert seen == [1.2, 1.1, 1.0, 1.1, 1.2]
    parent.deleteLater()
