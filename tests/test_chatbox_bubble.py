"""首页聊天气泡：状态优先级、与首页事件的对接。"""

from __future__ import annotations

import pytest

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.pages import page_index
from lcsay.ui.widgets.chatbox import (
    IDLE,
    PENDING_TIMEOUT_S,
    SENT,
    BubbleState,
)


@pytest.fixture(autouse=True)
def _chinese():
    previous = current_language()
    set_language("zh")
    yield
    set_language(previous)


def test_bubble_only_changes_when_something_reaches_vrchat():
    b = BubbleState()
    b.sent("こんにちは", "你好")
    b.set_phase("recording", now=100.0)                  # 开麦：上一条还在
    assert (b.view().mode, b.view().text, b.view().status) == (SENT, "こんにちは", "识别中…")
    b.caption("今天", "一起", False, now=101.0)
    assert (b.view().text, b.view().status) == ("こんにちは", "识别中：今天一起")
    b.caption("今天一起打吗", "", True, now=102.0)          # 定稿等翻译：气泡不换成原文
    assert (b.view().text, b.view().status) == ("こんにちは", "翻译中：今天一起打吗")
    b.set_phase("ready", now=103.0)
    b.sent("今日一緒にどう？", "今天一起打吗")
    assert (b.view().text, b.view().status) == ("今日一緒にどう？", "")


def test_first_sentence_never_puts_recognized_text_in_the_bubble():
    b = BubbleState()
    assert (b.view().mode, b.view().status) == (IDLE, "")
    b.set_phase("recording", now=1.0)
    b.caption("你好", "啊", False, now=2.0)
    view = b.view()
    assert (view.mode, view.status) == (IDLE, "识别中：你好啊")
    assert "你好" not in view.text


def test_every_page_shows_as_it_is_sent():
    b = BubbleState()
    b.caption("很长的一句", "", True, now=1.0)
    b.caption("下一句", "", True, now=2.0)
    b.page("page one", 1, 2, ("很长的一句",))
    assert (b.view().text, b.view().page, b.view().pages) == ("page one", 1, 2)
    assert b.view().status == "翻译中：下一句"
    b.page("page two", 2, 2, ("很长的一句",))
    b.sent("page two", "很长的一句", pages=2)              # 整句发完：后面排着的还在等
    assert (b.view().text, b.view().page, b.view().status) == ("page two", 2, "翻译中：下一句")


def test_later_sentences_keep_waiting():
    b = BubbleState()
    b.caption("第一句", "", True, now=1.0)
    b.caption("第二句", "", True, now=2.0)
    b.sent("one", "第一句")
    assert b.view().status == "翻译中：第二句"
    b.sent("two", "对不上的原文")                            # 认不出是哪句：都不再等
    assert b.view().status == ""


def test_status_clears_when_nothing_is_on_the_way():
    b = BubbleState()
    b.set_phase("recording", now=100.0)
    b.caption("说一半", "", False, now=101.0)
    b.set_phase("ready", now=102.0)                        # 没定稿就取消了
    assert (b.view().mode, b.view().status) == (IDLE, "")
    b.caption("丢了的句子", "", True, now=103.0)
    b.set_phase("ready", now=103.0 + PENDING_TIMEOUT_S + 1)
    assert b.view().status == ""


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh"))
    ensure_controllers(context)
    yield context
    set_language(previous)


def test_home_feeds_the_bubble(qtbot, ctx):
    from lcsay.ui.main_window import MainWindow

    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.show_page(page_index("home"))
    page = win.current_page
    emit = ctx.bridge.engine_event.emit
    page.on_state({"phase": "recording", "recording_s": 0.1})
    assert page.bubble.view().status == "识别中…"
    emit("caption", {"stable": "你好", "tentative": "啊", "final": False})
    assert (page.bubble.view().mode, page.bubble.view().status) == (IDLE, "识别中：你好啊")
    emit("caption", {"stable": "你好啊", "tentative": "", "final": True})
    assert (page.bubble.view().mode, page.bubble.view().status) == (IDLE, "翻译中：你好啊")
    emit("chatbox_page", {"text": "第一页", "page": 1, "pages": 2, "sources": ["你好啊"]})
    assert (page.bubble.view().text, page.bubble.view().page) == ("第一页", 1)
    box = {"address": "/chatbox/input", "args": ["こんにちは\n(你好啊)", True, False]}
    emit("published", {"channel": "mic", "src": "你好啊", "dst": "こんにちは", "chatbox": [box]})
    assert page.bubble.view().text == "こんにちは\n(你好啊)"
    emit("published", {"channel": "speaker", "src": "hi", "dst": "对方的话", "chatbox": []})
    assert page.bubble.view().text == "こんにちは\n(你好啊)"        # 对方的不进气泡
    page.on_state({"phase": "ready"})
    ctx.settings.osc_enabled = False
    emit("published", {"channel": "mic", "src": "再见", "dst": "またね", "chatbox": []})
    assert page.bubble.view().note == "OSC 已关闭 · 预览"
    page.bubble.set_caption("很长的一句话" * 60, "", False)
    win.show()
    assert not page.bubble.grab().isNull()
    win.rebuild_pages()                                        # 换界面语言：气泡内容还在
    assert win.current_page.bubble.view().mode == SENT
    ctx.session.clear()
    assert win.current_page.bubble.view().mode == IDLE
    win.allow_close()


def test_live_bubble_shows_exactly_what_vrchat_shows():
    b = BubbleState()
    b.sent("こんにちは (你好)", "你好")
    b.caption("今天一起", "打", False, now=2.0)
    b.live_box("こんにちは (你好)\n今天一起打…")            # 引擎报的、实际发给 chatbox 的字
    assert b.view().text == "こんにちは (你好)\n今天一起打…"
    b.live_box("")                                         # 这次没发：屏幕上还是那条
    b.caption("今天一起打吗", "", True, now=3.0)
    assert b.view().text == "こんにちは (你好)\n今天一起打…"


def test_status_sits_in_the_corner_of_the_card(qtbot, ctx):
    """识别中 / 翻译中在整张卡片的左下角，不在气泡下面，也不挡气泡自己的附注。"""
    from lcsay.ui.main_window import MainWindow

    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.resize(1100, 760)
    win.show_page(page_index("home"))
    win.show()
    page = win.current_page
    label, card = page.bubble_status, page.caption_card
    assert label.isHidden()
    page.bubble.show_sent("hi", note="没有发到 chatbox")
    page.bubble.set_caption("很长的一句话" * 20, "最后几个字", False)
    qtbot.waitUntil(lambda: label.y() + label.height() == card.height() - 8)
    assert label.x() == 22 and label.isVisible()
    assert label.text().startswith("识别中：") and label.text().endswith("最后几个字")
    assert label.geometry().right() < page.bubble.x() + page.bubble.free_left()
    assert page.bubble.foot_note(page.bubble.view()) == "没有发到 chatbox"
    page.bubble.set_caption("说完了", "", True)
    assert label.text() == "翻译中：说完了"
    page.bubble.show_sent("done", "说完了")
    assert label.isHidden()
    win.allow_close()
