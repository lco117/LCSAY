"""自绘标题栏：按钮、可拖动区域、最大化往返、关闭回调、主题。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.main_window import MainWindow


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    win = MainWindow(AppContext(Settings(theme="dark", ui_lang="zh")))
    qtbot.addWidget(win)
    win.resize(1100, 760)
    win.show()
    qtbot.waitExposed(win)
    yield win
    win.allow_close()
    win.close()
    set_language(previous)


@pytest.mark.parametrize("width", [1600, 1100, 1000])
def test_search_box_sits_in_the_middle_without_covering_anything(window, qtbot, width):
    window.resize(width, 760)
    bar = window.title_bar
    qtbot.waitUntil(lambda: bar.width() == window.width())
    box = bar.search_button.geometry()
    assert abs(box.center().x() - bar.width() // 2) <= 1
    assert box.left() > bar.title_label.geometry().right()
    assert box.right() < bar.theme_button.x()


def _center(win, widget) -> QPoint:
    return widget.mapTo(win, widget.rect().center())


def test_blank_title_bar_drags_but_buttons_click(window):
    bar = window.title_bar
    assert window._is_caption_point(_center(window, bar.title_label))
    assert window._is_caption_point(QPoint(bar.search_button.geometry().right() + 20, 20))
    for button in (bar.search_button, bar.theme_button, bar.min_button,
                   bar.max_button, bar.close_button):
        assert not window._is_caption_point(_center(window, button))
    assert not window._is_caption_point(QPoint(window.width() // 2, 200))


def test_maximize_roundtrip(window, qtbot):
    window.title_bar.max_button.click()
    qtbot.waitUntil(window.isMaximized, timeout=2000)
    window.title_bar.max_button.click()
    qtbot.waitUntil(lambda: not window.isMaximized(), timeout=2000)


def test_minimize_button(window, qtbot):
    window.title_bar.min_button.click()
    qtbot.waitUntil(window.isMinimized, timeout=2000)


def test_close_button_only_asks(window, qtbot):
    with qtbot.waitSignal(window.close_requested, timeout=2000):
        window.title_bar.close_button.click()
    assert window.isVisible()


def test_theme_button_cycles_theme(window):
    window.title_bar.theme_button.click()
    assert window.ctx.tokens.name == "light"
    assert window.title_bar.theme_button.toolTip() == "主题：浅色"
