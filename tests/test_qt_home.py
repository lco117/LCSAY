"""首页：表格、搜索、单击展开、换语言后记录还在。"""

from __future__ import annotations

import pytest

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.pages import page_index


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh"))
    ensure_controllers(context)
    yield context
    set_language(previous)


ROWS = [
    {"ts": 1.0, "channel": "mic", "src": "今天一起打副本吗", "dst": "ダンジョン行く？",
     "stt_ms": 800, "translate_ms": 600, "chatbox": [{"ok": True}]},
    {"ts": 2.0, "channel": "speaker", "src": "Sure thing", "dst": "好啊"},
    {"ts": 3.0, "channel": "ocr", "src": "Quest\nDone", "dst": "任务完成"},
]


def _home(qtbot, ctx):
    from lcsay.ui.main_window import MainWindow

    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.show_page(page_index("home"))
    return win, win.current_page


def test_rows_search_and_hint(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    for row in ROWS:
        ctx.bridge.engine_event.emit("published", row)
    assert page.model.rowCount() == 3
    assert page.table_hint.text() == "共 3 条"
    assert page.model.data(page.model.index(2, 2)) == "Quest / Done"   # 换行折成 /
    assert page.model.data(page.model.index(2, 6)) == "—"              # 屏幕文字不走 chatbox
    page.search.setText("好啊")
    assert page.model.rowCount() == 1
    assert page.search_hint.text() == "匹配 1 条"
    assert page.table_hint.text() == "共 3 条 · 显示 1 条"
    win.allow_close()


def test_single_click_toggles_detail(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    ctx.session.add(ROWS[0])
    win.show()
    page._on_row_clicked(page.model.index(0, 2))
    assert page.detail_box.isVisible()
    assert "单击同一行" in page.detail_text.toPlainText()
    page._on_row_clicked(page.model.index(0, 3))        # 再点同一行：收起
    assert not page.detail_box.isVisible()
    page._on_row_clicked(page.model.index(0, 2))
    page.detail_close.click()
    assert not page.detail_box.isVisible()
    win.allow_close()


def test_rows_survive_rebuild_and_clear(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    for row in ROWS:
        ctx.session.add(row)
    win.rebuild_pages()
    fresh = win.current_page
    assert fresh is not page
    assert fresh.model.rowCount() == 3
    fresh._clear()
    assert fresh.model.rowCount() == 0
    assert ctx.session.items == []
    win.allow_close()


def test_state_drives_pill_and_button(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    page.on_state({"phase": "recording", "recording_s": 2.4, "level": 0.5})
    assert page.pill.text == "录音中 2s"
    assert page.toggle_btn.text() == "结束"
    page.on_state({"phase": "ready", "recording_s": 0.0, "level": 0.0})
    assert page.pill.text == "就绪"
    assert page.toggle_btn.text() == "开始说话"
    win.allow_close()
