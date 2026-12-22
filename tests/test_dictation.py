"""说完一句就粘贴：顺序、按着修饰键时等松开、不往自己的窗口里贴、和原有自动粘贴不重复。"""

from __future__ import annotations

import threading
import time

import pytest

from lcsay import outputs
from lcsay.dictation import Dictation, spaced
from lcsay.engine import Engine
from lcsay.settings import Settings


def wait_for(condition, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return bool(condition())


class Desk:
    """假的桌面：记下贴了什么、复制了什么。"""

    def __init__(self, monkeypatch):
        self.pasted: list[str] = []
        self.copied: list[str] = []
        self.held = False
        self.mine = False
        self.fail: Exception | None = None
        monkeypatch.setattr(outputs, "held_modifier", lambda: self.held)
        monkeypatch.setattr(outputs, "foreground_is_mine", lambda: self.mine)
        monkeypatch.setattr(outputs, "paste_text", self.paste)
        monkeypatch.setattr(outputs, "set_clipboard",
                            lambda text: self.copied.append(text) or True)

    def paste(self, text, delay_ms=0):
        if self.fail is not None:
            error, self.fail = self.fail, None
            raise error
        self.pasted.append(text)
        return True


@pytest.fixture()
def desk(monkeypatch):
    return Desk(monkeypatch)


@pytest.fixture()
def dictation(desk):
    made = Dictation(lambda: 0)
    yield made
    made.close()


def test_space_after_languages_that_need_it():
    assert spaced(" Hello there. ") == "Hello there. "
    assert spaced("안녕하세요.") == "안녕하세요. "
    assert spaced("今天用 OK.") == "今天用 OK." and spaced("そうですね") == "そうですね"
    assert spaced("  ") == ""


def test_sentences_are_pasted_in_order(desk, dictation):
    for text in ("第一句。", "Second one.", "", "第三句。"):
        dictation.put(text)
    assert wait_for(lambda: "".join(desk.pasted) == "第一句。Second one. 第三句。")


def test_waits_until_the_held_hotkey_is_released(desk, dictation):
    desk.held = True
    dictation.put("按住说的")
    dictation.put("两句")
    time.sleep(0.15)
    assert desk.pasted == []                    # 按着 Ctrl / Alt 时发 Ctrl+V 会变成别的快捷键
    desk.held = False
    assert wait_for(lambda: desk.pasted == ["按住说的两句"])


def test_own_window_only_gets_a_copy(desk, dictation):
    desk.mine = True
    dictation.put("Hello.")
    assert wait_for(lambda: desk.copied == ["Hello."]) and desk.pasted == []


def test_one_failure_does_not_stop_the_rest(desk, dictation):
    desk.fail = OSError("占用")
    dictation.put("丢的")
    assert wait_for(lambda: desk.fail is None)
    dictation.put("还在")
    assert wait_for(lambda: desk.pasted == ["还在"])


def test_closing_ends_the_thread_even_while_a_key_is_held(desk):
    desk.held = True
    made = Dictation(lambda: 0)
    made.put("x")
    made.close()
    assert made._thread is not None
    made._thread.join(3.0)
    assert not made._thread.is_alive() and desk.pasted == []
    made.put("关了以后")
    assert made._queue.qsize() <= 1


# ---------------------------------------------------------------- 接进引擎
@pytest.fixture()
def engine(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    settings = Settings(osc_enabled=False, dictation_paste=True, clipboard_auto_paste=True,
                        clipboard_paste_when="each", history_enabled=False)
    made = Engine(lambda: settings)
    made.cfg = settings
    said: list[str] = []
    monkeypatch.setattr(made._dictation, "put", said.append)
    monkeypatch.setattr(made._incr, "feed", lambda *_a, **_kw: None)
    made.said = said
    yield made
    made.close()


def test_only_my_spoken_sentences_are_pasted(engine):
    engine.feed_sentence("我说的")
    engine.feed_sentence("对方说的", channel="speaker")
    engine.feed_sentence("打字发的", meta={"typed": True})
    assert engine.said == ["我说的"]
    engine.cfg.dictation_paste = False
    engine.feed_sentence("关了")
    assert engine.said == ["我说的"]


def test_the_other_auto_paste_pauses(engine, monkeypatch):
    pasted: list[str] = []
    monkeypatch.setattr("lcsay.engine.publish.paste_text",
                        lambda text, **_kw: pasted.append(text) or True)
    engine._on_published("hello", "你好", {})
    engine.cfg.clipboard_paste_when = "session"
    engine._paste_when_drained()
    assert pasted == [] and not engine._paste_pending
    engine.cfg.dictation_paste, engine.cfg.clipboard_paste_when = False, "each"
    engine._on_published("hello", "你好", {})
    assert pasted == ["hello"]


def test_a_translation_does_not_replace_what_is_being_pasted(monkeypatch):
    """写好剪贴板、还没按 Ctrl+V 的那一小会儿，别的线程不能把内容换掉。"""
    order: list[str] = []
    monkeypatch.setattr(outputs, "_write_clipboard", lambda text: order.append(text) or True)
    monkeypatch.setattr(outputs, "send_ctrl_v", lambda: order.append("粘贴") or True)
    monkeypatch.setattr(outputs, "PASTE_READ_S", 0.0)
    worker = threading.Thread(target=lambda: outputs.paste_text("原文", delay_ms=150))
    worker.start()
    assert wait_for(lambda: order == ["原文"])
    with outputs.CLIPBOARD:
        outputs.set_clipboard("译文")
    worker.join(3.0)
    assert order == ["原文", "粘贴", "译文"]
