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
    LISTENING,
    PENDING_TIMEOUT_S,
    SENT,
    SPEAKING,
    WAITING,
    BubbleState,
)


def test_state_priority():
    b = BubbleState()
    assert b.view().mode == IDLE
    b.set_phase("recording", 0.0, now=100.0)
    assert b.view().mode == LISTENING
    b.caption("今天", "一起", False, now=101.0)
    assert (b.view().mode, b.view().stable, b.view().tentative) == (SPEAKING, "今天", "一起")
    b.caption("今天一起打吗", "", True, now=102.0)
    assert (b.view().mode, b.view().stable) == (WAITING, "今天一起打吗")
    b.sent("今日一緒にどう？", "今天一起打吗", now=103.0)
    assert (b.view().mode, b.view().stable) == (SENT, "今日一緒にどう？")
    b.caption("好", "", False, now=104.0)                  # 又开口了：盖过上一条
    assert b.view().mode == SPEAKING


def test_later_sentences_keep_waiting():
    b = BubbleState()
    b.caption("第一句", "", True, now=1.0)
    b.caption("第二句", "", True, now=2.0)
    b.sent("one", "第一句", now=3.0)
    assert (b.view().mode, b.view().stable) == (WAITING, "第二句")
    b.sent("two", "对不上的原文", now=4.0)                    # 认不出是哪句：都不再等
    assert b.view().mode == SENT


def test_phase_changes_clear_stale_content():
    b = BubbleState()
    b.sent("old", now=10.0)
    b.set_phase("recording", 0.0, now=100.0)               # 新的一段：收起上一段
    assert b.view().mode == LISTENING
    b.caption("说一半", "", False, now=101.0)
    b.set_phase("ready", now=102.0)                        # 没定稿就取消了
    assert b.view().mode == IDLE
    b.caption("丢了的句子", "", True, now=103.0)
    b.set_phase("ready", now=103.0 + PENDING_TIMEOUT_S + 1)
    assert b.view().mode == IDLE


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
    assert page.bubble.view().mode == LISTENING
    emit("caption", {"stable": "你好", "tentative": "啊", "final": False})
    assert page.bubble.view().mode == SPEAKING
    emit("caption", {"stable": "你好啊", "tentative": "", "final": True})
    assert page.bubble.view().mode == WAITING
    box = {"address": "/chatbox/input", "args": ["こんにちは\n(你好啊)", True, False]}
    emit("published", {"channel": "mic", "src": "你好啊", "dst": "こんにちは", "chatbox": [box]})
    assert page.bubble.view().stable == "こんにちは\n(你好啊)"
    emit("published", {"channel": "speaker", "src": "hi", "dst": "对方的话", "chatbox": []})
    assert page.bubble.view().stable == "こんにちは\n(你好啊)"        # 对方的不进气泡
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
    b.sent("こんにちは (你好)", "你好", now=1.0)
    b.caption("今天一起", "打", False, now=2.0)
    b.box = "こんにちは (你好)\n今天一起打…"                 # 引擎报的、实际发给 chatbox 的字
    view = b.view()
    assert (view.mode, view.stable, view.tentative) == (SPEAKING, b.box, "")


def test_when_vrchat_shows_nothing_live_the_last_message_stays():
    b = BubbleState()
    b.sent("こんにちは (你好)", "你好", now=1.0)
    b.caption("今天一起", "打", False, now=2.0)
    b.box = ""
    view = b.view()
    assert (view.mode, view.stable) == (SENT, "こんにちは (你好)")
    assert "今天一起打" in view.note
    b.caption("今天一起打吗", "", True, now=3.0)           # 定稿：回到原来的流程，并清掉
    assert b.box is None
