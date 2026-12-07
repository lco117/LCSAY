"""朗读卡片：默认收起、按状态出提示、静音联动时给改按键触发的按钮。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.widgets.tts_card import TtsCard


class Tts:
    status = ("ok", "CABLE Input")

    def sync(self):
        pass


class Engine:
    tts = Tts()


@pytest.fixture()
def card(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    ctx = AppContext(Settings(ui_lang="zh"))
    ctx.engine = Engine()
    made = TtsCard(ctx)
    qtbot.addWidget(made)
    yield made
    set_language(previous)


def test_card_follows_switch_status_and_trigger_mode(card, monkeypatch):
    assert card.state.isHidden() and card.voice.isHidden()
    card.switch.setChecked(True)
    assert not card.state.isHidden() and card.cable_row.isHidden()
    assert card.voice.isHidden() and not card.trigger_row.isHidden()
    card.more_btn.setChecked(True)
    assert not card.voice.isHidden() and card.cable_row.isHidden()
    card.trigger_btn.click()
    assert card.ctx.settings.mode == "ptt" and card.trigger_row.isHidden()
    assert card.online_note.isHidden()
    card.ctx.settings.tts_engine = "fish"
    card.reload_choices()
    assert not card.online_note.isHidden() and "Fish Audio" in card.online_note.text()
    assert all(not w.isHidden() for w in card.fish_widgets)
    assert card.voice.isHidden() and card.edge_voice.isHidden()
    monkeypatch.setattr(card.ctx.engine.tts, "status", ("no_cable", ""))
    card._tick()
    assert not card.cable_row.isHidden() and "虚拟声卡" in card.state.text()
