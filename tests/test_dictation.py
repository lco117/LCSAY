"""边说边粘贴：定下来的字先贴、说完补上剩下的、按着修饰键时等松开、不往自己的窗口里贴、
和原有自动粘贴不重复。"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from lcsay import outputs
from lcsay.dictation import Dictation, rest_after, run_on, settled, spaced
from lcsay.engine import PHASE_RECORDING, Engine
from lcsay.engine.mic import autostop_after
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
        self.front = 1
        self.places: list[tuple[int, str]] = []
        self.fail: Exception | None = None
        monkeypatch.setattr(outputs, "held_modifier", lambda: self.held)
        monkeypatch.setattr(outputs, "foreground_is_mine", lambda: self.mine)
        monkeypatch.setattr(outputs, "foreground_window", lambda: 99 if self.mine else self.front)
        monkeypatch.setattr(outputs, "paste_text", self.paste)
        monkeypatch.setattr(outputs, "set_clipboard",
                            lambda text: self.copied.append(text) or True)

    def paste(self, text, delay_ms=0, window=0):
        if self.fail is not None:
            error, self.fail = self.fail, None
            raise error
        self.pasted.append(text)
        self.places.append((window, text))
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


@pytest.mark.parametrize(("ahead", "first", "again", "second", "whole"), [
    ("先去吃饭。然后", "先去吃饭。", "然后", "然后看电影。", "先去吃饭。然后看电影。"),
    ("Let us eat. Then we", "Let us eat.", "Then we", "Then we go.", "Let us eat. Then we go. "),
])
def test_a_long_sentence_cut_in_two_is_not_pasted_twice(desk, dictation, ahead, first, again,
                                                        second, whole):
    """说得太长从中间切开时，后半截开头的几个字已经贴出去了。"""
    dictation.follow(ahead + " ")
    assert wait_for(lambda: desk.pasted == [ahead])
    dictation.follow(first)
    dictation.put(first, True)
    dictation.follow(again + " ")
    desk.front = 2                                              # 切走了：两截当一句，等切回来再贴
    dictation.put(second)
    time.sleep(0.6)
    assert desk.pasted == [ahead]
    desk.front = 1
    assert wait_for(lambda: "".join(desk.pasted) == whole)
    dictation.put("好。")
    assert wait_for(lambda: "".join(desk.pasted) == whole + "好。")


def test_a_cut_before_anything_ahead_was_pasted_goes_on_as_usual(desk, dictation):
    dictation.follow("先去")
    dictation.put("先去吃饭。", True)
    dictation.follow("然后")
    dictation.put("然后看电影。")
    assert wait_for(lambda: "".join(desk.pasted) == "先去吃饭。然后看电影。")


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

    def paste(text, delay_ms=0, window=0):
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


@pytest.fixture()
def away(desk):
    """说到一半切走了：头几个字贴在 1 号窗口，现在在 2 号窗口，剩下的在等。"""
    told: list[bool] = []
    made = Dictation(lambda: 0, enabled=lambda: desk.enabled, on_away=told.append)
    desk.enabled, desk.told = True, told
    made.follow("今天天气")
    assert wait_for(lambda: desk.places == [(1, "今天天气")])
    desk.front = 2
    made.put("今天天气不错。")
    assert wait_for(lambda: told == [True])
    yield made
    made.close()


def test_the_rest_waits_until_i_switch_back(desk, away):
    time.sleep(0.25)
    assert desk.pasted == ["今天天气"]
    desk.front = 1
    assert wait_for(lambda: desk.places[1:] == [(1, "不错。")])
    assert wait_for(lambda: desk.told == [True, False])


def test_a_new_sentence_goes_to_the_new_window(desk, away):
    away.follow("出去玩")
    assert wait_for(lambda: desk.places[1:] == [(2, "出去玩")])
    away.put("出去玩吧。")
    assert wait_for(lambda: desk.places[2:] == [(2, "吧。")])
    desk.front = 1                              # 上一句剩下的已经不要了
    time.sleep(0.25)
    assert len(desk.places) == 3 and desk.told == [True, False]


def test_a_glance_at_lcsay_does_not_drop_the_rest(desk, away):
    desk.mine = True
    away.follow("出去玩")
    time.sleep(0.25)
    assert len(desk.pasted) == 1 and desk.copied == []
    desk.mine, desk.front = False, 1
    assert wait_for(lambda: "".join(desk.pasted) == "今天天气不错。出去玩")


def test_a_finished_sentence_said_in_lcsay_is_copied(desk, away):
    desk.mine = True
    away.put("新的一句。")
    assert wait_for(lambda: desk.copied == ["新的一句。"])
    assert wait_for(lambda: desk.told == [True, False]) and len(desk.pasted) == 1


def test_words_follow_me_to_the_new_window_unless_asked_to_wait(desk):
    """默认：说到一半切了窗口，剩下的贴进当时正在用的窗口，不用等。"""
    told: list[bool] = []
    made = Dictation(lambda: 0, on_away=told.append, pinned=lambda: False)
    try:
        made.follow("今天天气")
        assert wait_for(lambda: desk.places == [(1, "今天天气")])
        desk.front = 2
        made.put("今天天气不错。")
        assert wait_for(lambda: desk.places[1:] == [(2, "不错。")])
        assert told == [] and not Settings().dictation_same_window
    finally:
        made.close()


def test_turning_it_off_while_waiting_lets_the_rest_go(desk):
    pinned = [True]
    made = Dictation(lambda: 0, pinned=lambda: pinned[0])
    try:
        made.follow("今天天气")
        assert wait_for(lambda: len(desk.places) == 1)
        desk.front = 2
        made.put("今天天气不错。")
        time.sleep(0.25)
        assert len(desk.places) == 1
        pinned[0] = False
        assert wait_for(lambda: desk.places[1:] == [(2, "不错。")])
    finally:
        made.close()


def test_the_rest_is_dropped_when_switched_off_or_too_late(desk, away, monkeypatch):
    desk.enabled = False
    assert wait_for(lambda: desk.told == [True, False])
    desk.enabled = True
    monkeypatch.setattr("lcsay.dictation.AWAY_KEEP_S", 0.2)
    away.follow("出去玩")
    assert wait_for(lambda: desk.places[1:] == [(2, "出去玩")])
    desk.front = 3
    away.put("出去玩吧。")
    assert wait_for(lambda: desk.told == [True, False, True, False])
    desk.front = 2
    time.sleep(0.25)
    assert len(desk.places) == 2


def test_switching_right_before_the_paste_does_not_hit_the_new_window(monkeypatch):
    front, sent = [1], []
    monkeypatch.setattr(outputs, "set_clipboard", lambda _text: front.__setitem__(0, 2) or True)
    monkeypatch.setattr(outputs, "held_modifier", lambda: False)
    monkeypatch.setattr(outputs, "foreground_window", lambda: front[0])
    monkeypatch.setattr(outputs, "send_ctrl_v", lambda: sent.append(1) or True)
    assert not outputs.paste_text("字", delay_ms=0, window=1) and sent == []
    assert outputs.paste_text("字", delay_ms=0, window=2) and sent == [1]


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
    monkeypatch.setattr(made._dictation, "put",
                        lambda text, more=False: said.append(text + "+" * more))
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


def test_a_cut_sentence_is_marked_for_pasting(engine):
    engine._caption._rolling = SimpleNamespace(final_cut=True)
    engine._caption._on_final("先去吃饭。")
    engine._caption._rolling = SimpleNamespace(final_cut=False)
    engine._caption._on_final("然后看电影。")
    engine._caption._rolling = None
    assert engine.said == ["先去吃饭。+", "然后看电影。"]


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


# ---------------------------------------------------------------- 很久没说话就停止录音
class QuietMic:
    """打开成功、一直没声音的麦克风。"""

    def __init__(self, *_a, **_kw):
        pass

    def start(self):
        pass

    def stop(self):
        pass


@pytest.fixture()
def talking(engine, monkeypatch):
    """能真的开始录音的引擎；安静半秒左右就算「很久没说话」。"""
    monkeypatch.setattr("lcsay.engine.mic.MicStream", QuietMic)
    monkeypatch.setattr("lcsay.engine.mic.autostop_after", lambda _s: 0.6)
    engine.cfg.dictation_autostop = True
    engine.asr = SimpleNamespace(transcribe=lambda _pcm: SimpleNamespace(text=""),
                                 try_transcribe=lambda _pcm: None, close=lambda: None)
    engine._incr = MagicMock(active=False)               # 不要真的连翻译端点
    engine._incr.snapshot.return_value = {}
    monkeypatch.setattr(engine.stats, "save", lambda: None)
    engine.heard = []
    monkeypatch.setattr(engine, "emit", lambda name, data: engine.heard.append((name, data)))
    yield engine
    engine.cancel()


def stopped(engine) -> bool:
    return any(name == "dictation_stopped" for name, _data in engine.heard)


def test_a_forgotten_recording_stops_by_itself(talking):
    talking.toggle()
    assert wait_for(lambda: stopped(talking)) and talking.phase != PHASE_RECORDING


def test_talking_keeps_it_going_and_noise_does_not(talking):
    talking.toggle()
    started = time.time()
    while time.time() - started < 1.6:                    # 一直有新的字
        talking._caption._on_partial("说" * int((time.time() - started) * 20 + 1), "")
        time.sleep(0.05)
    assert talking.phase == PHASE_RECORDING and not stopped(talking)
    said = talking._caption.stable
    until = time.time() + 5
    while time.time() < until and not stopped(talking):   # 杂音：同一句反复被认出来
        talking._caption._on_partial(said, "")
        time.sleep(0.05)
    assert stopped(talking)


def test_only_what_i_started_by_a_press_stops_by_itself(talking):
    """按住说话、跟着游戏里的麦克风走：什么时候停由手和游戏说了算。"""
    talking.begin()
    time.sleep(1.5)
    assert talking.phase == PHASE_RECORDING
    talking.end()
    assert wait_for(lambda: talking.phase != "finalizing")
    talking.toggle()
    talking.begin()                                       # 按了热键，又在游戏里开了麦
    time.sleep(1.5)
    assert talking.phase == PHASE_RECORDING and not stopped(talking)


def test_switching_it_on_midway_counts_from_that_moment(talking):
    talking.cfg.dictation_autostop = False
    talking.toggle()
    time.sleep(1.5)
    assert talking.phase == PHASE_RECORDING
    at = time.time()
    talking.cfg.dictation_autostop = True
    assert wait_for(lambda: stopped(talking)) and time.time() - at >= 0.5


def test_slow_recognition_is_not_taken_for_silence(talking, monkeypatch):
    """整句说完才出字的识别：正说着的那句还没出字，不算安静；太久没出字就不等了。"""
    monkeypatch.setattr("lcsay.engine.mic.result_due", lambda _s: 2.5)
    monkeypatch.setattr("lcsay.engine.caption.CaptionService.speaking", True)
    talking.toggle()
    time.sleep(1.5)
    assert talking.phase == PHASE_RECORDING and not stopped(talking)
    assert wait_for(lambda: stopped(talking))


def test_quiet_time_goes_from_one_second_to_a_thousand():
    s = Settings()
    assert not s.dictation_autostop and autostop_after(s) == s.dictation_autostop_s
    for given, kept in ((0, 1), (1, 1), (1000, 1000), (5000, 1000)):
        assert Settings.from_dict({"dictation_autostop_s": given}).dictation_autostop_s == kept
