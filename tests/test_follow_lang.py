"""气泡语言跟着对方换：什么时候换、什么时候不动，换的时候界面怎么跟上。"""

from __future__ import annotations

import pytest

from lcsay.follow_lang import FRESH_S, LangFollower, spoken
from lcsay.settings import Settings

JA, EN, ZH = "今日はとても楽しかったです", "I really like this place", "这个地方我很喜欢"


@pytest.mark.parametrize("text, heard, lang", [
    (JA, "ja", "ja"), (EN, "en", "en"), (ZH, "zh", "zh"), ("呢個地方好靚呀", "yue", "zh"),
    (JA, "", "ja"), (EN, "", "en"),
    ("ครับ", "th", ""), ("สวัสดีครับ ยินดีที่ได้รู้จัก", "", ""),
    ("Yeah.", "en", ""), ("うん", "ja", ""),                     # 太短：识别常认错
    ("新男子出了一个模型", "en", ""),                              # 说是英语，写的却是汉字
    ("สวัสดีครับ ยินดีที่ได้รู้จัก", "th", "th"), ("Hallo wie geht es dir", "xx", ""),
])
def test_what_language_a_sentence_is_in(text, heard, lang):
    assert spoken(text, heard) == lang


class Clock:
    now = 0.0

    def __call__(self):
        self.now += 1.0
        return self.now


def feed(follower, *said, mine="zh", place=""):
    lang = {JA: "ja", EN: "en", ZH: "zh"}
    return [follower.hear(text, lang[text], mine, place) for text in said]


def test_says_it_once_when_the_language_changes():
    follower = LangFollower(Clock())
    assert feed(follower, *[JA] * 6) == ["", "", "", "ja", "", ""]
    assert feed(follower, EN, EN, EN, EN, EN) == ["", "", "", "en", ""]


def test_my_own_language_and_mixed_company_change_nothing():
    follower = LangFollower(Clock())
    assert not any(feed(follower, *[ZH] * 9))
    assert not any(feed(follower, *[JA, EN] * 8))
    # 中间夹着中文不打断：最近 5 句外语里凑够 4 句日语的那一下说一声
    assert [x for x in feed(follower, *[ZH, JA] * 4) if x] == ["ja"]


def test_old_sentences_do_not_count():
    clock = Clock()
    follower = LangFollower(clock)
    feed(follower, JA, JA, JA)
    clock.now += FRESH_S
    assert not any(feed(follower, JA, JA, JA))


def test_a_new_room_starts_over():
    """我自己改回了英语：同一间房里不再动，换了房间、对方又在说日语时才再换。"""
    follower = LangFollower(Clock())
    assert "ja" in feed(follower, *[JA] * 4, place="a")
    assert not any(feed(follower, *[JA] * 9, place="a"))
    assert feed(follower, *[JA] * 4, place="b")[-1] == "ja"


def test_app_switches_the_target_language(qtbot, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from lcsay.i18n import current_language, set_language
    from lcsay.ui.app import LcsayQtApp
    from lcsay.ui.context import AppContext

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    ctx = AppContext(Settings(ui_lang="zh", target_lang="en", second_lang_enabled=True,
                              second_target_lang="ja", follow_lang=True))
    changed: list[str] = []
    ctx.settings_changed.connect(changed.append)
    said: list[str] = []
    ctx.status.connect(said.append)
    app = SimpleNamespace(ctx=ctx)
    LcsayQtApp._follow_lang(app, "ja")                          # type: ignore[arg-type]
    assert (ctx.settings.target_lang, ctx.settings.second_target_lang) == ("ja", "en")
    assert changed == ["target_lang", "second_target_lang"]
    assert said == ["对方在说日语，气泡改翻成日语"]
    ctx.settings.follow_lang = False
    LcsayQtApp._follow_lang(app, "ko")                          # type: ignore[arg-type]
    assert ctx.settings.target_lang == "ja"
    set_language(previous)
