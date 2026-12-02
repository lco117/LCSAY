"""Qt 主窗口骨架：侧边栏、切页、主题、状态栏分档。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.main_window import MainWindow
from lcsay.ui.pages import PAGES, page_index
from lcsay.ui.theme import build_qss, tokens_for


@pytest.fixture()
def window(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    ctx = AppContext(Settings(theme="dark", ui_lang="zh"))
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    yield win
    win.allow_close()
    win.close()
    set_language(previous)


def test_sidebar_has_original_nine_tabs(window):
    labels = [label for _icon, label in window.sidebar._items]
    assert labels == ["控制", "统计", "语音识别", "热词表", "图像识别",
                      "翻译", "输出", "日志", "关于"]
    assert window.stack.count() == len(PAGES) == 9


def test_click_switches_page(window, qtbot):
    window.show()
    qtbot.waitExposed(window)
    window.sidebar.buttons[page_index("log")].click()
    assert window.stack.currentIndex() == page_index("log")
    assert window.sidebar.index == page_index("log")
    assert window.sidebar.buttons[page_index("log")].property("active") == "true"


def test_sidebar_collapse_hides_text(window, qtbot):
    window.sidebar.set_collapsed(True, animate=False)
    assert all(button.text() == "" for button in window.sidebar.buttons)
    assert window.sidebar.width() == 64
    window.sidebar.set_collapsed(False, animate=False)
    assert window.sidebar.buttons[0].text().strip() == "控制"


def test_theme_cycle_updates_title(window):
    ctx = window.ctx
    assert ctx.tokens.name == "dark"
    ctx.cycle_theme()
    assert ctx.tokens.name == "light"
    assert ctx.settings.theme == "light"
    assert window.title_bar.theme_button.text() == "主题：浅色"


def test_status_level(window):
    window.set_status("保存失败")
    assert window.status_label.property("level") == "error"
    window.set_status("请先加载模型")
    assert window.status_label.property("level") == "warn"
    window.set_status("模型已下载完成")
    assert window.status_label.property("level") == "info"


def test_close_is_intercepted(window, qtbot):
    window.show()
    with qtbot.waitSignal(window.close_requested, timeout=1000):
        window.close()
    assert window.isVisible()


@pytest.mark.parametrize("name", ["dark", "light"])
def test_qss_builds(name):
    qss = build_qss(tokens_for(name))
    assert "QWidget#Sidebar" in qss
    assert tokens_for(name).accent in qss
