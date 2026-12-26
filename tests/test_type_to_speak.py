"""打字说话：和说出来的一句走同一条路，但不自动粘贴回自己的输入框。"""

from __future__ import annotations

import pytest

from lcsay.engine import Engine
from lcsay.engine import publish as engine_module
from lcsay.settings import Settings


@pytest.fixture()
def engine(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    settings = Settings(osc_enabled=False, clipboard_auto_paste=True,
                        clipboard_paste_when="each", history_enabled=True)
    events: list[tuple[str, dict]] = []
    made = Engine(lambda: settings, on_event=lambda n, p: events.append((n, p)))
    made.events = events
    made.settings_obj = settings
    yield made
    made.journal.close()


def test_typed_sentences_go_down_the_mic_path(engine, monkeypatch):
    fed: list[tuple] = []
    monkeypatch.setattr(engine, "_ensure_channel_queue", lambda: fed.append(("queue",)))
    monkeypatch.setattr(engine._incr, "feed",
                        lambda s, meta=None, channel="mic": fed.append((s, meta, channel)))
    assert engine.say_text("  你好。今天天气不错。 ") == {"ok": True, "sentences": 2}
    assert fed[0] == ("queue",)                # 没在录音也得先把翻译队列拉起来
    assert [c for _s, _m, c in fed[1:]] == ["mic", "mic"]
    assert all(m["typed"] and m["line"] for _s, m, _c in fed[1:])
    assert engine.say_text("   ") == {"ok": False, "sentences": 0}


def test_typed_publish_never_auto_pastes(engine, monkeypatch):
    pasted: list[str] = []
    monkeypatch.setattr(engine_module, "paste_text", lambda text, **_kw: pasted.append(text))
    engine._on_published("hello", "你好", {"channel": "mic", "typed": True})
    assert pasted == [] and engine._session_pairs == []
    engine._on_published("bye", "再见", {"channel": "mic"})
    assert len(pasted) == 1
    assert [n for n, _p in engine.events].count("published") == 2


def test_type_line_sends_and_recalls(qtbot, tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt

    from lcsay.ui.context import AppContext
    from lcsay.ui.widgets.type_box import TypeLine

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ctx = AppContext(Settings())
    said: list[str] = []
    typing: list[bool] = []

    class Fake:
        def say_text(self, text):
            said.append(text)

        def set_typing(self, on):
            typing.append(on)

    line = TypeLine(ctx)
    qtbot.addWidget(line)
    line.setText("先打的")
    assert line.submit() is False and line.text() == "先打的"   # 引擎没好：字不能丢
    ctx.engine = Fake()
    qtbot.keyClick(line, Qt.Key.Key_Return)
    qtbot.keyClicks(line, "second")
    qtbot.keyClick(line, Qt.Key.Key_Return)
    assert said == ["先打的", "second"] and typing and line.text() == ""
    qtbot.keyClicks(line, "x")
    qtbot.keyClick(line, Qt.Key.Key_Up)
    qtbot.keyClick(line, Qt.Key.Key_Up)
    assert line.text() == "先打的"
    qtbot.keyClick(line, Qt.Key.Key_Down)
    qtbot.keyClick(line, Qt.Key.Key_Down)
    assert line.text() == "x"                              # 翻回来是正在打的那句
    qtbot.keyClick(line, Qt.Key.Key_Escape)
    assert line.text() == "" and typing[-1] is False


def test_quick_input_pops_up_and_hides_after_sending(qtbot, tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt

    from lcsay.ui import quick_input
    from lcsay.ui.context import AppContext

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(quick_input, "bring_to_front", lambda _h: None)
    ctx = AppContext(Settings())
    ctx.engine = type("E", (), {"say_text": lambda self, t: None,
                                "set_typing": lambda self, on: None})()
    box = quick_input.QuickInput(ctx)
    qtbot.addWidget(box)
    box.popup()
    assert box.isVisible()
    box.line.setText("hi")
    qtbot.keyClick(box.line, Qt.Key.Key_Return)
    assert not box.isVisible() and ctx.typed == ["hi"]


def test_phrases_are_kept_short_and_unique():
    from lcsay import phrases

    assert phrases.clean([" a ", "a", "", 3, "b"]) == ["a", "b"]
    assert phrases.clean("junk") == []
    items, added = phrases.add([str(i) for i in range(phrases.LIMIT)], "more")
    assert not added and len(items) == phrases.LIMIT
    assert phrases.add(["a"], " a ") == (["a"], False)
    assert phrases.add(["a"], "b") == (["a", "b"], True)
    assert phrases.remove(["a", "b"], "a") == ["b"]


def test_quick_input_saves_and_sends_phrases(qtbot, tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from lcsay import phrases
    from lcsay.i18n import tr
    from lcsay.ui import quick_input
    from lcsay.ui.context import AppContext

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(quick_input, "bring_to_front", lambda _h: None)
    ctx = AppContext(Settings())
    said: list[str] = []
    ctx.engine = type("E", (), {"say_text": lambda self, t: said.append(t),
                                "set_typing": lambda self, on: None})()
    box = quick_input.QuickInput(ctx)
    qtbot.addWidget(box)
    box.popup()

    def pick(words):
        menu = box.build_menu()
        next(a for a in menu.actions() if words in a.text()).trigger()

    box.line.setText("等我一下")
    pick(tr("把框里的字存为常用语"))
    assert ctx.settings.phrases == ["等我一下"] and box.isVisible()
    qtbot.waitUntil(box._glow.isActive, timeout=2000)          # ☆ 亮一下，说明存进去了
    box.line.setText("打到一半")
    pick("等我一下\tAlt+1")
    assert said == ["等我一下"] and box.line.text() == "打到一半" and not box.isVisible()
    box.say_phrase(5)                                   # 没有第 6 条：什么都不发
    assert said == ["等我一下"]
    ctx.typed.append("刚发的")                          # 框空着：可以存刚发过的那句
    box.line.clear()
    pick("刚发的")
    assert ctx.settings.phrases == ["等我一下", "刚发的"]
    ctx.settings.phrases = [str(i) for i in range(phrases.LIMIT)]
    box.line.setText("再来一句")
    full = tr("已经存满 {n} 条，删一条才能再存", n=phrases.LIMIT)
    assert not next(a for a in box.build_menu().actions() if a.text() == full).isEnabled()
    assert Settings.from_dict({"phrases": ["x"]}).phrases == ["x"]


def test_typing_indicator_goes_out_when_the_box_is_hidden(qtbot, tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from lcsay.ui.context import AppContext
    from lcsay.ui.widgets.type_box import TypeLine

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ctx = AppContext(Settings())
    typing: list[bool] = []
    ctx.engine = type("E", (), {"set_typing": lambda self, on: typing.append(on)})()
    line = TypeLine(ctx)
    qtbot.addWidget(line)
    line.show()
    qtbot.keyClicks(line, "half")
    line.hide()
    assert typing[-1] is False and line.text() == "half"


def test_alt_number_sends_a_phrase_while_typing(qtbot, tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt

    from lcsay.ui import quick_input
    from lcsay.ui.context import AppContext

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(quick_input, "bring_to_front", lambda _h: None)
    ctx = AppContext(Settings(phrases=["一", "二"]))
    said: list[str] = []
    ctx.engine = type("E", (), {"say_text": lambda self, t: said.append(t),
                                "set_typing": lambda self, on: None})()
    box = quick_input.QuickInput(ctx)
    qtbot.addWidget(box)
    box.popup()
    box.activateWindow()
    qtbot.waitUntil(box.isActiveWindow, timeout=2000)
    qtbot.keyClick(box.line, Qt.Key.Key_2, Qt.KeyboardModifier.AltModifier)
    qtbot.waitUntil(lambda: said == ["二"], timeout=2000)
    assert not box.isVisible() and box.line.text() == ""


@pytest.fixture()
def talker(qtbot, tmp_path, monkeypatch):
    """(上下文, 说出去的话, 冒出来的提示)"""
    from lcsay.i18n import current_language, set_language
    from lcsay.ui.context import AppContext

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    ctx = AppContext(Settings(ui_lang="zh"))
    said: list[str] = []
    told: list[str] = []
    ctx.engine = type("Fake", (), {"say_text": lambda _self, text: said.append(text)})()
    monkeypatch.setattr(ctx, "flash", lambda text, *_a, **_k: told.append(text))
    yield ctx, said, told
    set_language(previous)


def _labels(menu):
    return [a.text() for a in menu.actions() if not a.isSeparator()]


def test_phrase_menu_offers_some_until_one_is_saved(qtbot, talker):
    from PySide6.QtWidgets import QWidget

    from lcsay.ui import phrase_menu

    ctx, said, _told = talker
    parent = QWidget()
    qtbot.addWidget(parent)
    menu = phrase_menu.build(ctx, parent)
    title, first = menu.actions()[:2]
    assert not title.isEnabled() and first.text() == phrase_menu.SUGGESTED[0]
    first.trigger()                                  # 现成的只是存下来，不会马上发出去
    assert ctx.settings.phrases == [phrase_menu.SUGGESTED[0]] and not said
    menu = phrase_menu.build(ctx, parent, "  你们 & 我们  ")
    assert _labels(menu)[0].startswith("1  ") and "把框里的字存为常用语" in _labels(menu)
    menu.actions()[0].trigger()
    assert said == [phrase_menu.SUGGESTED[0]]
    next(a for a in menu.actions() if a.text() == "把框里的字存为常用语").trigger()
    assert ctx.settings.phrases[1] == "你们 & 我们"
    menu = phrase_menu.build(ctx, parent, "你们 & 我们")
    assert _labels(menu)[1] == "2  你们 && 我们" and "把框里的字存为常用语" not in _labels(menu)
    phrase_menu.forget(ctx, "你们 & 我们")
    assert len(ctx.settings.phrases) == 1


def test_phrases_can_be_sent_by_number(talker):
    from lcsay.ui import phrase_menu
    from lcsay.ui.quick_actions import quick_actions

    ctx, said, told = talker
    ctx.settings.phrases = ["第一句", "第二句"]
    assert phrase_menu.say_number(ctx, 2) and said == ["第二句"]
    assert not phrase_menu.say_number(ctx, 3) and told == ["还没有第 3 条常用语"]
    assert "发常用语：第一句" in [entry.title for entry in quick_actions(ctx)]


def test_a_phrase_that_cannot_be_sent_only_warns(talker):
    from lcsay.ui import phrase_menu

    ctx, _said, told = talker

    def broken(_text):
        raise RuntimeError("翻译队列没起来")

    ctx.engine.say_text = broken
    assert not phrase_menu.say(ctx, "你好") and "翻译队列没起来" in told[0]
    ctx.engine = None
    assert not phrase_menu.say(ctx, "你好") and len(told) == 2
