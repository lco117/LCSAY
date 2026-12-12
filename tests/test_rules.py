"""发送前的文字规则。"""

from __future__ import annotations

import time

from lcsay import rules
from lcsay.incr import IncrementalTranslator
from lcsay.rules import APPEND, DST, FIXED, REPLACE, SKIP, SRC, Rule
from lcsay.settings import Settings
from lcsay.translator import MockTranslator
from lcsay.ui.context import AppContext


def run(table, text):
    plan = rules.plan(table, text)
    return None if plan.skip else plan.finish(f"<{plan.src}>")


def test_actions():
    assert run([Rule(SRC, "退下", SKIP)], "你先退下吧") is None
    assert run([Rule(SRC, "镜子", REPLACE, "mirror")], "镜子呢") == "<mirror呢>"
    assert run([Rule(SRC, "哈哈", APPEND, " www")], "哈哈") == "<哈哈> www"
    assert run([Rule(SRC, "暗号", FIXED, "固定的话")], "说个暗号") == "固定的话"
    assert run([Rule(DST, "BAD", REPLACE, "")], "a bad word") == "<a  word>"
    assert run([Rule(DST, "x", SKIP)], "X") is None
    assert run([Rule(SRC, "", SKIP)], "没填完的规则不起作用") is not None


def test_bad_config_is_tolerated():
    assert rules.clean("乱写") == []
    assert rules.clean([1, {"where": "?", "action": "?", "find": 5}]) == [Rule(SRC, "5")]


def test_pipeline_skips_replaces_and_leaves_typed_alone():
    table = [Rule(SRC, "退下", SKIP), Rule(DST, "你好", REPLACE, "嗨")]
    settings = Settings(rules=rules.dump(table),
                        min_interval_s=0.0)
    sent: list[str] = []
    skipped: list[bool] = []
    translator = MockTranslator()
    flow = IncrementalTranslator(
        translator_factory=lambda *_: translator, config_provider=lambda: settings,
        send=lambda text, gap, **_kw: sent.append(text), on_skipped=lambda: skipped.append(True))
    flow.begin()
    for sentence, meta in (("退下", None), ("你好", None), ("退下", {"typed": True})):
        flow.feed(sentence, meta)
        time.sleep(0.6)
    assert flow.wait_drained(5)
    flow.end()
    assert skipped == [True] and not flow.failed
    assert [dst.split()[-1] for dst, _src in flow.published] == ["嗨", "退下"]


def test_card_saves_as_you_type(qtbot, tmp_path, monkeypatch):
    from lcsay.ui.widgets.rules_card import RulesCard

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ctx = AppContext(Settings())
    card = RulesCard(ctx)
    qtbot.addWidget(card)
    row = card.add(Rule())
    row.needle.setText("退下")
    row.action.setCurrentIndex(row.action.findData(SKIP))
    assert ctx.settings.rules == [{"where": "src", "find": "退下", "action": "skip", "text": ""}]
    ctx.save_now()
    assert Settings.load().rules == ctx.settings.rules
    card.remove(row)
    assert ctx.settings.rules == []
