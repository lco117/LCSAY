"""边说边粘贴：定下来的字先贴、说完补上剩下的、按着修饰键时等松开、不往自己的窗口里贴、
和原有自动粘贴不重复。"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from lcsay import outputs
from lcsay.dictation import Dictation, rest_after, run_on, settled, spaced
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


@pytest.mark.parametrize(("stable", "ready"), [
    ("今天天气", "今天天气"), ("今天天气，", "今天天气"), ("。", ""),
    ("我在用 OBS", "我在用"), ("我在用 OBS 录", "我在用 OBS 录"), ("圆周率是3.", "圆周率是"),
    ("I want to go", "I want to"), ("I want to go ", "I want to go"), ("I don'", "I"),
    ("안녕하세요 저", "안녕하세요"), ("そうですね、じゃあ", "そうですね、じゃあ"),
])
def test_open_words_and_closing_marks_wait(stable, ready):
    """句尾的标点还会变、外文单词可能才听到一半：先不贴，贴了收不回来。"""
    assert settled(stable) == ready


@pytest.mark.parametrize(("done", "text", "rest"), [
    ("", "你好。", "你好。"), ("今天", "今天天气不错。", "天气不错。"), ("你好", "你好", ""),
    ("我觉得那个三个点", "我觉得那个，三个点在等。", "在等。"),          # 只改了标点
    ("真想你像朵蝴蝶", "好想你，像只蝴蝶飞低", "飞低"),                   # 前面改了字：接着往后贴
    ("今天的", "今天天气不错", "天气不错"),                               # 末尾那个字改了：不能漏字
    ("今天天气不错", "今天天气。", "。"),                                 # 定稿比贴出去的还短
    ("I want to", "I wanted to go. ", " go. "), ("Hello", "Hello there. ", " there. "),
    ("Hello", "Yellow there. ", " Yellow there. "),                       # 单词不能粘在一起
])
def test_the_rest_continues_from_what_was_pasted(done, text, rest):
    assert rest_after(done, text) == rest


def test_sentences_run_on_without_line_breaks():
    assert run_on(["你好。", "", "今天天气不错。"]) == "你好。今天天气不错。"
    assert run_on(["Hello.", "How are you?"]) == "Hello. How are you?"
    assert run_on(["Hola (你好)", "Bien (很好)"]) == "Hola (你好) Bien (很好)"
    pinyin = ["很好\nhěn hǎo", "不好\nbù hǎo"]                   # 带注音的一句就占两行
    assert run_on(pinyin) == "很好\nhěn hǎo\n不好\nbù hǎo"
    assert run_on([]) == ""


def test_confirmed_words_are_pasted_before_the_sentence_ends(desk, dictation):
    dictation.follow("今天天气")
    assert wait_for(lambda: desk.pasted == ["今天天气"])
    dictation.follow("今天天气")                                # 没有新的字
    dictation.follow("今天")                                    # 识别改主意时会先缩短
    dictation.follow("今天天气不错，")
    assert wait_for(lambda: desk.pasted == ["今天天气", "不错"])
    dictation.put("今天天气不错，出去玩吧。")
    dictation.follow("好")                                      # 下一句从头算
    dictation.put("好。")
    assert wait_for(lambda: "".join(desk.pasted) == "今天天气不错，出去玩吧。好。")


def test_words_changed_later_are_neither_lost_nor_pasted_twice(desk, dictation):
    dictation.follow("我觉得那个三个点")
    dictation.put("我觉得，那个三个点很好。")
    dictation.follow("I want")
    dictation.put("I want to go.")
    dictation.put("OK")
    assert wait_for(lambda: "".join(desk.pasted) == "我觉得那个三个点很好。I want to go. OK ")


def test_a_leftover_space_goes_with_the_next_sentence(desk, dictation):
    dictation.follow("Hello there ")
    assert wait_for(lambda: desk.pasted == ["Hello there"])
    dictation.put("Hello there")                                # 只剩句尾的空格，单独贴不出去
    dictation.put("Bye.")
    assert wait_for(lambda: "".join(desk.pasted) == "Hello there Bye. ")


def test_a_new_recording_starts_from_scratch(desk, dictation):
    dictation.follow("今天天气")
    assert wait_for(lambda: desk.pasted == ["今天天气"])
    dictation.forget()
    dictation.put("今天天气不错")
    assert wait_for(lambda: desk.pasted == ["今天天气", "今天天气不错"])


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
    dictation.follow("Hello there ")            # 半句不复制：剪贴板里要的是整句
    dictation.put("Hello there.")
    assert wait_for(lambda: desk.copied == ["Hello there."]) and desk.pasted == []


def test_words_said_before_switching_windows_are_kept(desk, dictation, monkeypatch):
    """开始说话时焦点还在 LCSAY 上，说到一半切到聊天窗口：前半句也要贴过去。"""
    looked: list[bool] = []
    monkeypatch.setattr(outputs, "foreground_is_mine",
                        lambda: looked.append(desk.mine) or desk.mine)
    desk.mine = True
    dictation.follow("今天天气")
    assert wait_for(lambda: looked == [True]) and desk.pasted == desk.copied == []
    desk.mine = False
    dictation.put("今天天气不错。")
    assert wait_for(lambda: desk.pasted == ["今天天气不错。"]) and desk.copied == []


def test_a_hotkey_pressed_at_the_last_moment_does_not_lose_words(desk, dictation, monkeypatch):
    """正要贴的时候按下停止录音的热键：松手后补上，那几个字不能丢。"""
    tries: list[str] = []

    def paste(text, delay_ms=0):
        tries.append(text)
        if len(tries) == 1:
            desk.held = True
            return False
        return desk.paste(text)

    monkeypatch.setattr(outputs, "paste_text", paste)
    dictation.put("最后几个字。")
    assert wait_for(lambda: tries == ["最后几个字。"])
    time.sleep(0.1)
    assert tries == ["最后几个字。"]              # 还按着：等
    desk.held = False
    assert wait_for(lambda: desk.pasted == ["最后几个字。"])


def test_ctrl_v_is_only_sent_with_no_modifier_down(monkeypatch):
    held, sent = iter([True, True, False]), []
    monkeypatch.setattr(outputs, "set_clipboard", lambda _text: True)
    monkeypatch.setattr(outputs, "held_modifier", lambda: next(held))
    monkeypatch.setattr(outputs, "send_ctrl_v", lambda: sent.append(1) or True)
    assert outputs.paste_text("字", delay_ms=0) and sent == [1]
    monkeypatch.setattr(outputs, "held_modifier", lambda: True)
    monkeypatch.setattr(outputs, "RELEASE_WAIT_S", 0.05)
    assert not outputs.paste_text("字", delay_ms=0) and sent == [1]     # 一直按着：这次不发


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
    monkeypatch.setattr(made._dictation, "follow", lambda text: said.append(f"{text}…"))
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


def test_the_microphone_pastes_while_i_am_still_talking(engine):
    engine._caption._on_partial("今天天气", "不")
    engine._caption._on_final("今天天气不错。")
    assert engine.said == ["今天天气…", "今天天气不错。"]
    engine.asr = SimpleNamespace(streaming=True)     # Edge 没说完的字没有标点：等一句说完再贴
    engine._caption._on_partial("然后去吃火锅", "")
    engine._caption._on_final("然后，去吃火锅。")
    engine.asr, engine.cfg.dictation_paste = None, False
    engine._caption._on_partial("关了", "")
    assert engine.said[2:] == ["然后，去吃火锅。"]


def test_native_dictation_uses_committed_only(engine, monkeypatch):
    engine.asr = SimpleNamespace(streaming=True)
    engine.asr_info["native_streaming"] = True
    monkeypatch.setattr(outputs, "foreground_window", lambda: 10)
    engine._caption._on_partial("今天天气", "可能会变")
    engine._caption._on_final("今天天气不错。")
    assert engine.said == ["今天天气…", "今天天气不错。"]


def test_changed_focus_between_clipboard_and_keypress(monkeypatch):
    current = [10]
    clipboard, sent = [], []
    waiting = threading.Event()

    def wait_release(_timeout):
        if not waiting.is_set():
            current[0] = 20
            waiting.set()
        return True

    monkeypatch.setattr(outputs, "foreground_window", lambda: current[0])
    monkeypatch.setattr(outputs, "foreground_is_mine", lambda: False)
    monkeypatch.setattr(outputs, "held_modifier", lambda: False)
    monkeypatch.setattr(outputs, "set_clipboard", lambda t: clipboard.append(t) or True)
    monkeypatch.setattr(outputs, "wait_release", wait_release)
    monkeypatch.setattr(outputs, "send_ctrl_v",
                        lambda: sent.append((current[0], clipboard[-1])) or True)
    made = Dictation(lambda: 0)
    try:
        made.guard_window()
        made.follow("今天")
        assert waiting.wait(5)
        assert not sent
        current[0] = 10
        assert wait_for(lambda: sent == [(10, "今天")])
        made.follow("今天")
        made.put("今天天气好。")
        assert wait_for(lambda: sent == [(10, "今天"), (10, "天气好。")])
    finally:
        made.close()


def test_native_consecutive_recordings_keep_queued_end(desk, dictation, monkeypatch):
    monkeypatch.setattr(outputs, "foreground_window", lambda: 10)
    monkeypatch.setattr(outputs, "paste_text", lambda text, **kw: desk.pasted.append(text) or True)
    desk.held = True
    dictation.guard_window(new_recording=True)
    dictation.follow("第一句")
    dictation.put("第一句。")
    dictation.guard_window(new_recording=True)
    dictation.put("第二句。")
    desk.held = False
    assert wait_for(lambda: "".join(desk.pasted) == "第一句。第二句。")


def test_empty_final_clears_only_the_dictation_cursor(desk, dictation):
    dictation.follow("请回答")
    dictation.reset_sentence()
    dictation.follow("好的")
    assert wait_for(lambda: "".join(desk.pasted) == "请回答好的")


def test_cancel_invalidates_waiting_dictation(monkeypatch):
    focused = [10]
    checked = threading.Event()
    sent = []

    def foreground():
        if focused[0] == 20:
            checked.set()
        return focused[0]

    monkeypatch.setattr(outputs, "foreground_window", foreground)
    monkeypatch.setattr(outputs, "foreground_is_mine", lambda: False)
    monkeypatch.setattr(outputs, "held_modifier", lambda: False)
    monkeypatch.setattr(outputs, "paste_text", lambda text, **kw: sent.append(text) or True)
    made = Dictation(lambda: 0)
    try:
        made.guard_window()
        focused[0] = 20
        made.follow("旧话")
        assert checked.wait(5)
        made.forget()
        made.guard_window()
        made.put("新话")
        assert wait_for(lambda: sent == ["新话"])
    finally:
        made.close()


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
