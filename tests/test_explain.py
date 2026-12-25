"""讲解一句、总结一场会话、把译文翻回来：发出去的是什么，拿回来怎么摆。"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMenu, QWidget

from lcsay import explain
from lcsay.explain import Asker, Part, Stopped, Talk
from lcsay.history_store import HistoryStore
from lcsay.settings import Settings
from lcsay.slang import known
from lcsay.translator_llm import LLMTranslator, TranslatorConfig, TranslatorError
from lcsay.ui import back_check
from lcsay.ui.context import AppContext
from lcsay.ui.dialogs import ask_card


class Model:
    """记下问了什么，按顺序回答。"""

    def __init__(self, *answers):
        self.asked: list = []
        self.answers = list(answers)

    def ask(self, system, user):
        self.asked.append((system, user))
        return self.answers.pop(0) if self.answers else "- ok"

    def close(self):
        pass


def asker(*answers) -> tuple[Asker, Model]:
    made = Asker(Settings())
    made.close()
    made._model = model = Model(*answers)
    return made, model


@pytest.mark.parametrize("engine, fine", [("index", True), ("openai", True), ("local", False),
                                          ("deepl", False), ("edge", False)])
def test_only_general_models_can_be_asked(engine, fine):
    assert explain.can_ask(Settings(engine=engine)) is fine
    if not fine:
        with pytest.raises(explain.CannotAsk):
            Asker(Settings(engine=engine))


def test_slang_meanings_go_along_only_when_used():
    assert [w for w, _ in known("No cap, I’m down")] == ["No cap", "I'm down"]
    assert known("The server is down, wear a cap at midnight") == []
    assert [w for w, _ in known("草生えるんだけど、それガチ？")] == ["草生える", "ガチ"]
    assert known("草原に行こう") == [] and known("それは草むら") == []
    assert [w[-1] for w, _ in known("草！") + known("それは草")] == ["草", "草"]
    made, model = asker("好", "好")
    made.explain("no cap", "zh")
    made.explain("nice weather", "zh")
    assert "no cap = seriously" in model.asked[0][0] and "确切意思" not in model.asked[1][0]


def test_names_stay_on_this_computer():
    made, model = asker("- P1 invited Me; P2 and P12 will come")
    talks = [Talk(1.0, "Luna", "Luna here, is Kai coming?"), Talk(2.0, "", "hello luna"),
             Talk(3.0, "Kai", "yes")]
    parts = made.summarize(talks, "en", "I")
    sent = model.asked[0][1]
    assert "luna" not in sent.lower() and "Kai" not in sent
    assert sent.splitlines() == ["P1: P1 here, is P2 coming?", "Me: hello P1", "P2: yes"]
    assert parts == [Part(1.0, 3.0, "- Luna invited I; Kai and P12 will come")]


def test_chinese_names_leave_no_gaps():
    made, _model = asker("- 大家聊天，P1 说周六见，Me会去")
    parts = made.summarize([Talk(1.0, "小月", "周六见")], "zh", "我")
    assert parts[0].text == "- 大家聊天，小月说周六见，我会去"


def test_the_word_for_an_unknown_speaker_is_left_alone():
    made, model = asker()
    made.summarize([Talk(1.0, "对方", "你问过对方没有", named=False)], "zh", "我")
    assert model.asked[0][1] == "P1: 你问过对方没有"


def test_long_chats_are_cut_into_parts():
    made, model = asker()
    talks = [Talk(float(i), "A", "x" * 300) for i in range(30)]
    steps: list = []
    parts = made.summarize(talks, "zh", "我", progress=lambda at, n: steps.append((at, n)))
    assert len(parts) == len(model.asked) == len(steps) > 1
    assert all(len(user) <= explain.PART_CHARS + 10 for _system, user in model.asked)
    assert parts[0].start == 0.0 and parts[-1].stop == 29.0
    with pytest.raises(Stopped):
        made.summarize(talks, "zh", "我", stopped=lambda: True)


def test_nothing_to_summarize():
    made, model = asker()
    assert made.summarize([Talk(1.0, "", "  ")], "zh", "我") == [] and not model.asked


def test_markdown_and_echoed_labels_are_removed():
    text = "这句话整体是什么意思：**挺好**\n\n词：意思\n原词：goes hard：意思：很酷\n* 一条\n# 标题"
    assert explain.tidy(text) == "挺好\ngoes hard：很酷\n- 一条\n标题"
    assert explain.tidy("a：甲\na：甲\nb：乙") == "a：甲\nb：乙"


def test_model_that_thinks_too_long_gets_more_room():
    made = LLMTranslator(TranslatorConfig(max_tokens=100))
    limits: list = []

    def chat(_messages):
        limits.append((made._reason.extra or {}).get("max_tokens"))
        made._reason.finish = "length" if len(limits) == 1 else "stop"
        return "<think>…" if len(limits) == 1 else "<think>a</think> answer"

    made._chat = chat
    assert made.ask("s", "u") == "answer" and limits == [None, 2048]
    made._chat = lambda _messages: ""
    with pytest.raises(TranslatorError):
        made.ask("s", "u")
    made.close()


def test_summary_lives_and_dies_with_the_session(tmp_path):
    store = HistoryStore(tmp_path)
    sid = store.new_session()
    store.add_line(sid, "speaker", "hi")
    store.set_summary(sid, "- 周六去水族馆\n")
    assert store.session(sid)["summary"] == "- 周六去水族馆"
    assert [s["id"] for s in store.sessions(search="水族馆")] == [sid]
    store.delete_session(sid)
    assert not store.sessions(search="水族馆")
    store.close()


def test_written_shows_times_only_when_split():
    start = time.mktime((2026, 1, 2, 20, 0, 0, 0, 0, -1))
    assert ask_card.written([Part(start, start + 60, "- a")]) == "- a"
    both = ask_card.written([Part(start, start + 60, "- a"), Part(start + 60, start + 120, "- b")])
    assert both == "20:00–20:01\n- a\n\n20:01–20:02\n- b"


def test_right_click_offers_what_fits(qapp):
    ctx = AppContext(Settings())
    holder = QWidget()

    def offered(*args) -> int:
        menu = QMenu(holder)
        ask_card.add_line_actions(ctx, menu, *args)
        return len(menu.actions())

    assert offered(True, "你好", "hello") == 1
    assert offered(True, "你好", "") == 0
    assert offered(False, "hello", "你好") == 1
    assert offered(False, "你好", "你好") == 0        # 本来就是我的语言，没翻译
    assert offered(False, "", "") == 0


def test_search_box_offers_the_last_lines(qapp, monkeypatch):
    from lcsay.ui import quick_actions

    monkeypatch.setattr(quick_actions, "current_language", lambda: "zh")
    ctx = AppContext(Settings())
    ctx.engine = SimpleNamespace(recent=[
        {"channel": "speaker", "src": "that goes hard", "dst": "太帅了"},
        {"channel": "speaker", "src": "你好呀", "dst": "你好呀"},
        {"channel": "mic", "src": "谢谢", "dst": "thanks"},
        {"channel": "ocr", "src": "EXIT", "dst": "出口"}])
    assert quick_actions._last_said(ctx) == ("谢谢", "thanks")
    assert quick_actions._last_heard(ctx) == ("that goes hard", "太帅了")
    ctx.engine.recent = []
    assert quick_actions._last_said(ctx) is None and quick_actions._last_heard(ctx) is None


def test_every_sentence_comes_back(qapp, monkeypatch):
    ctx = AppContext(Settings(target_lang="en", source_lang="zh"))
    asked: list = []
    posted: list = []
    monkeypatch.setattr(ctx.bridge, "post", lambda name, data=None: posted.append((name, data)))
    checker = back_check.BackChecker(ctx, ctx)
    checker._translate = SimpleNamespace(close=lambda: None)

    def translate(text, source, target):
        asked.append((text, source, target))
        return "回来了"

    checker._translate = translate
    monkeypatch.setattr(back_check.threading, "Thread",
                        lambda target, **_kw: SimpleNamespace(start=target))
    item = {"channel": "mic", "src": "我先去吃饭了", "dst": "Going to eat\nご飯行く"}
    checker._on_event("published", item)
    assert not asked                             # 默认关
    ctx.settings.back_check = True
    checker._on_event("published", item)
    assert asked == [("Going to eat", "auto", "zh")]
    assert posted[0][0] == "plugin_note" and posted[0][1]["text"] == "回来了"
    checker._on_event("published", dict(item, channel="speaker"))
    checker._on_event("published", dict(item, src="好的"))
    ctx.settings.target_lang = "zh-Hant"
    checker._on_event("published", item)
    assert len(asked) == 1
