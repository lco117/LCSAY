"""灌进统计和历史数据后，把首页、历史、统计页实际画一遍。

冒烟性质：查的是「有数据时不崩、该出现的东西在」，不逐像素对画面。
"""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QMenu, QWidget

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    from lcsay.engine import Engine
    from lcsay.ui.main_window import MainWindow

    settings = Settings(ui_lang="zh", history_enabled=True)
    ctx = AppContext(settings)
    ctx.engine = Engine(lambda: ctx.settings, on_event=ctx.bridge.post)
    main = MainWindow(ctx)
    qtbot.addWidget(main)
    main.resize(1100, 800)
    main.show()
    yield main
    main.allow_close()
    main.close()
    ctx._save_timer.stop()
    ctx.engine.journal.close()
    set_language(previous)


def paint(widget: QWidget) -> None:
    QApplication.processEvents()
    widget.grab()


def test_stats_page_with_numbers(qtbot, window):
    window.show_page_key("stats")
    page = window.current_page
    page.refresh()
    paint(window)                                   # 空数据的画法
    stats = window.ctx.engine.stats
    stats.record_session_start()
    stats.record_recording(125)
    for i, channel in enumerate(("mic", "mic", "speaker", "ocr")):
        stats.record_publish("原文" * 4, "translation", "en", "zh",
                             stt_ms=200 + i, translate_ms=300 + i, channel=channel)
    stats.record_guard(1, 1, 1)
    stats.record_pages({"pages_sent": 5, "multi_page": 1, "pages_max": 3,
                        "page_hist": {"1": 2, "3": 1}})
    stats.record_osc(3)
    stats.record_clipboard()
    stats.record_model_load("cpu", 1.5)
    page.refresh()
    paint(window)
    for widget in page.findChildren(QWidget):
        if widget.isVisible():
            widget.grab()
    assert page.cards["sentences"].text() == "4"


def test_history_pages_with_lines(qtbot, window, monkeypatch):
    class Menu(QMenu):                              # 不真弹
        def exec(self, *_a):
            return None

        def popup(self, *_a):
            return None

    from lcsay.ui.history import chat_view

    if hasattr(chat_view, "QMenu"):
        monkeypatch.setattr(chat_view, "QMenu", Menu)
    journal = window.ctx.engine.journal
    lines = [journal.line("mic", "你好世界", np.zeros(16000, np.float32)),
             journal.line("speaker", "hello there"),
             journal.line("ocr", "Start game")]
    for number in lines:
        journal.translated(number, "译文")
    journal.wait_idle()
    store = journal.store
    person = journal.book()
    window.show_page_key("history")
    page = window.current_page
    page.on_shown()
    paint(window)
    page.open_session(journal.session)
    paint(window)
    chat = page.chat
    assert chat.bubbles
    chat.set_panel(True, animate=False)
    paint(window)
    for line in lines:
        chat.editing.add(line)
    chat.refresh(to_bottom=True)
    paint(window)
    for widget in chat.findChildren(QWidget):
        if widget.isVisible():
            widget.grab()
    chat.set_filter("mic")
    chat.refresh(anchor=lines[0])
    chat.set_panel(False, animate=False)
    paint(window)
    assert person is not None and store.lines(journal.session)


def test_home_bubble_events(qtbot, window):
    window.show_page_key("home")
    page = window.current_page
    bridge = window.ctx.bridge
    bridge.engine_event.emit("chatbox_live", {"text": "边说边翻"})
    bridge.engine_event.emit("chatbox_page",
                             {"text": "第一页", "page": 1, "pages": 2, "sources": ["a"]})
    paint(window)
    bridge.engine_event.emit("bubble_edit_done", {"timed_out": True, "text": "改"})
    bridge.engine_event.emit("clear_chatbox", {})
    page._show_in_bubble({"src": "a", "dst": "b", "chatbox": [{"args": ["x"]}, {"args": ["y"]}]})
    page._show_in_bubble({"src": "a", "dst": "a", "untranslated": True})
    page._show_in_bubble({"src": "a", "dst": "b"})
    paint(window)
    for state in ({"state": "loading"}, {"state": "ready", "seconds": 2},
                  {"state": "failed", "error": "no memory"}):
        bridge.engine_event.emit("local_model", state)
        paint(window)
    for phase in ("recording", "finalizing", "idle"):
        page.on_state({"phase": phase, "recording": phase == "recording",
                       "spectrum": [0.3] * 14, "level": 0.5})
        paint(window)
    page._on_caption("稳定", "尾巴")
    page._on_caption("整句", "", True)
    page._on_theme(window.ctx.tokens)
    paint(window)
    for widget in page.findChildren(QWidget):
        if widget.isVisible():
            widget.grab()
