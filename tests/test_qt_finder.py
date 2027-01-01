"""设置搜索：目录从现成的控件扫出来，选中就跳过去并圈出那一行。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QObject, Qt

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.pages import page_index
from lcsay.ui.widgets.finder import Entry, RowFlash, pinyin_keys, search


@pytest.fixture
def win(qtbot, tmp_path, monkeypatch):
    from lcsay.ui.main_window import MainWindow

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh"))
    ensure_controllers(context)
    window = MainWindow(context)
    qtbot.addWidget(window)
    window.show()
    yield window
    window.allow_close()
    set_language(previous)


def _open(win, qtbot, text: str) -> list[str]:
    win.pages[page_index("translate")]
    win.toggle_finder()
    win.finder.edit.setText(text)
    return win.finder.hits()


def test_ranking_prefers_title_over_description():
    target = QObject()
    entries = [Entry("别的", "a", "x", "甲", "代理端口的说明", target),    # type: ignore[arg-type]
               Entry("走代理", "a", "x", "甲", "", target),                 # type: ignore[arg-type]
               Entry("代理端口", "a", "x", "甲", "", target)]               # type: ignore[arg-type]
    assert [e.title for e in search(entries, "代理")] == ["代理端口", "走代理", "别的"]
    assert [e.title for e in search(entries, "代理 说明")] == ["别的"]      # 几个词都要对上
    assert search(entries, "没有这个") == []


def test_pinyin_and_initials():
    assert pinyin_keys("代理端口") == ("dailiduankou", "dldk")
    assert pinyin_keys("Proxy") == ("", "")
    entry = Entry("代理端口", "a", "x", "甲")
    assert search([entry], "daili") == [entry] and search([entry], "dldk") == [entry]


def test_empty_query_lists_every_page(win, qtbot):
    from lcsay.ui.pages import PAGES

    assert len(_open(win, qtbot, "")) == len(PAGES)


def test_finds_rows_switches_options_and_jumps(win, qtbot):
    assert "请求超时" in _open(win, qtbot, "超时")
    win.finder.edit.setText("deepl")                    # 只出现在下拉选项里
    assert "翻译引擎" in win.finder.hits()
    win.finder.edit.setText("请求超时")
    qtbot.keyClick(win.finder.edit, Qt.Key.Key_Return)
    assert not win.finder.isVisible()
    assert win.current_page.spec.key == "translate"
    qtbot.waitUntil(lambda: bool(win.current_page.findChildren(RowFlash)))
    qtbot.waitUntil(lambda: not win.current_page.findChildren(RowFlash), timeout=5000)


def test_hidden_row_says_why(win, qtbot):
    _open(win, qtbot, "DeepL API Key")                  # 引擎没选 DeepL，这一行没显示
    qtbot.keyClick(win.finder.edit, Qt.Key.Key_Return)
    assert win.current_page.spec.key == "translate"
    assert "没有显示" in win.toast.text()


@pytest.mark.parametrize("backend", ["cpu", "alifun"])
def test_same_name_twice_goes_to_the_one_on_screen(win, backend):
    """本地和阿里云各有一个「识别模型」，在同一张卡片里，同一时间只显示一个。"""
    from lcsay.ui.widgets.finder import scan

    win.ctx.settings.asr_backend = backend
    win.show_page_key("asr")
    page = win.current_page
    page._show_backend_note()
    hits = [e for e in scan(page, "asr", "asr", "语音识别") if e.title == "识别模型"]
    assert len(hits) == 1 and hits[0].target.isVisibleTo(page), backend


def test_words_behind_question_marks_are_found_too(win, qtbot):
    win.pages[page_index("speaker")]
    assert "监听设备" in _open(win, qtbot, "虚拟声卡")              # 这一行后面的「?」
    win.finder.edit.setText("独占全屏")
    assert "扬声器窗口" in win.finder.hits()                      # 卡片标题后面的「?」


def test_keys_move_wrap_and_close(win, qtbot):
    _open(win, qtbot, "")
    last = win.finder.list.count() - 1
    qtbot.keyClick(win.finder.edit, Qt.Key.Key_Up)
    assert win.finder.list.currentRow() == last
    qtbot.keyClick(win.finder.edit, Qt.Key.Key_Down)
    assert win.finder.list.currentRow() == 0
    qtbot.keyClick(win.finder.edit, Qt.Key.Key_Escape)
    assert not win.finder.isVisible()


def test_nothing_found_message(win, qtbot):
    assert _open(win, qtbot, "zzzz") == []
    assert win.finder.empty.text() == "没有找到「zzzz」"
    qtbot.keyClick(win.finder.edit, Qt.Key.Key_Return)          # 没得选：回车不动
    assert win.finder.isVisible()


def test_actions_run_instead_of_jumping(win, qtbot, monkeypatch):
    posted: list[str] = []
    monkeypatch.setattr(win.ctx.bridge, "post", lambda name, _payload: posted.append(name))
    before = win.stack.currentIndex()
    assert _open(win, qtbot, "清空聊天气泡")[0] == "清空聊天气泡"
    qtbot.keyClick(win.finder.edit, Qt.Key.Key_Return)
    assert posted == ["clear_chatbox"] and win.stack.currentIndex() == before
    assert not win.finder.isVisible()


def test_action_names_follow_the_state(win):
    from lcsay.ui.quick_actions import quick_actions

    def titles():
        return [entry.title for entry in quick_actions(win.ctx)]

    s = win.ctx.settings
    s.tts_enabled = False
    assert "打开同声传译" in titles() and "停止朗读" not in titles()
    s.tts_enabled = True
    assert "关闭同声传译" in titles() and "停止朗读" in titles()
    s.speaker_view = "window"
    assert "再看一眼刚才的字幕" not in titles()
    win.ctx.scenes.save_as("日语")
    win.ctx.scenes.save_as("英语")
    assert "切到场景「日语」" in titles() and "切到场景「英语」" not in titles()


def test_does_not_cover_a_dialog(win):
    win.host.choice("标题", "正文", [("好", True, "primary")])
    win.toggle_finder()
    assert not win.finder.isVisible()


def test_waits_for_the_first_run_guide(win):
    """引导自己管翻页和 Esc：这时弹出搜索，按 Esc 会把引导一起关掉。"""
    from lcsay.ui.dialogs.wizard import Wizard

    guide = Wizard(win.ctx, win)
    guide.render()
    before = win.stack.currentIndex()
    win.toggle_finder()
    win.find_here()
    win.step_page(1)
    assert not win.finder.isVisible() and win.stack.currentIndex() == before
    guide.close()
    win.toggle_finder()
    assert win.finder.isVisible()


def test_ctrl_f_prefers_the_page_search_box(win, monkeypatch):
    asked: list[str] = []
    box = win.current_page.search
    monkeypatch.setattr(box, "setFocus", lambda *_a: asked.append("home"))
    win.find_here()
    assert asked == ["home"] and not win.finder.isVisible()
    win.show_page_key("translate")
    win.find_here()
    assert win.finder.isVisible()


def test_step_page_wraps(win):
    win.step_page(-1)
    assert win.stack.currentIndex() == len(win.pages) - 1
    win.step_page(1)
    assert win.stack.currentIndex() == 0


def test_user_words_stay_out_of_the_index(qtbot, tmp_path, monkeypatch):
    """热词是用户自己的内容，不当设置项列出来。"""
    from lcsay.ui.main_window import MainWindow

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    context = AppContext(Settings(ui_lang="zh", hotword_enabled=True, hotwords="绝密词"))
    ensure_controllers(context)
    window = MainWindow(context)
    qtbot.addWidget(window)
    window.pages[page_index("hotwords")]
    assert all("绝密词" not in entry.title for entry in window._entries())
    window.allow_close()


def test_last_result_looks_in_the_session_history(win, qtbot):
    from lcsay.engine import Engine

    win.ctx.engine = engine = Engine(lambda: win.ctx.settings, on_event=win.ctx.bridge.post)
    journal = engine.journal
    sid = journal.store.new_session()
    journal.store.add_line(sid, "mic", "芒果汁很好喝")
    win.toggle_finder()
    win.finder.edit.setText("芒果")
    assert win.finder.hits() == ["在会话历史里搜「芒果」"]
    qtbot.keyClick(win.finder.edit, Qt.Key.Key_Return)
    page = win.current_page
    assert page.spec.key == "history" and page.sessions.search.text() == "芒果"
    qtbot.waitUntil(lambda: sid in page.sessions.hits, timeout=5000)
    win.toggle_finder()
    win.finder.edit.setText("清空聊天气泡")                       # 有别的结果时排在最后
    assert win.finder.hits()[0] == "清空聊天气泡" and "会话历史" in win.finder.hits()[-1]
    engine.close()
