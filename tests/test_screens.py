"""自己摆位置的窗口：换屏以后真实大小要和画的内容对得上。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QWidget

from lcsay.ui import screens


def test_window_returns_to_its_screen_every_time_it_is_shown(qtbot, monkeypatch):
    adopted: list[QWidget] = []
    checked: list[QWidget] = []
    monkeypatch.setattr(screens, "adopt", lambda w, screen=None: adopted.append(w) or False)
    monkeypatch.setattr(screens, "refit", lambda w: checked.append(w) or False)
    window = QWidget()
    qtbot.addWidget(window)
    screens.ScreenKeeper(window)
    window.show()
    assert adopted == [window]                       # 亮出来之前就挂回去了
    qtbot.waitUntil(lambda: checked == [window])     # 亮出来之后再核对一次大小
    window.hide()
    window.show()
    qtbot.waitUntil(lambda: len(checked) == 2)


def test_screen_changes_only_touch_visible_windows(qtbot, monkeypatch):
    checked: list[QWidget] = []
    placed: list[str] = []
    monkeypatch.setattr(screens, "refit", lambda w: checked.append(w) or False)
    window = QWidget()
    qtbot.addWidget(window)
    keeper = screens.ScreenKeeper(window, lambda: placed.append("placed"))
    keeper._settled()
    assert not placed and not checked                # 藏着的等下次显示
    window.show()
    qtbot.waitUntil(lambda: len(checked) == 1)
    keeper._settled()
    assert placed == ["placed"] and len(checked) == 2


def test_size_is_reset_only_when_it_does_not_match(qtbot, monkeypatch):
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(200, 40)
    assert screens.refit(window) is False            # 问不到系统窗口的大小：不动
    want = screens.wanted_size(window)
    monkeypatch.setattr(screens, "native_size", lambda _w: (want[0] + 1, want[1]))
    assert screens.refit(window) is False            # 取整误差


def test_floating_windows_all_have_a_keeper(qtbot):
    from PySide6.QtCore import QPoint

    from lcsay.ui.overlay_bar import OverlayBar
    from lcsay.ui.pin_window import PinWindow
    from lcsay.ui.subtitle import SubtitleWindow
    from lcsay.ui.theme import tokens_for

    bar = OverlayBar(tokens_for("dark"))
    subtitle = SubtitleWindow(QPoint(400, 400), True)
    pin = PinWindow(tokens_for("dark"))
    for window in (subtitle, pin):
        qtbot.addWidget(window)
    try:
        for window in (bar.capsule, bar.grip, bar.history_win, subtitle, pin):
            assert window.findChild(screens.ScreenKeeper) is not None, type(window).__name__
    finally:
        bar.close()
