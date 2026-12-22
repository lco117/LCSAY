"""同声传译卡片：按状态和引擎出行、高级选项常开、静音联动时给改按键触发的按钮。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.widgets.tts_card import TtsCard


class Tts:
    status = ("ok", "CABLE Input")
    listening = ("ok", "耳机 (USB Audio)")

    def sync(self):
        pass

    def apply_volume(self):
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


def test_extra_text_lives_in_help_dots(card):
    name = card.hotkey_help.accessibleName()
    assert card.ctx.settings.tts_stop_hotkey.split("+")[-1].lower() in name.lower()


def test_card_follows_switch_status_and_trigger_mode(card, monkeypatch):
    # 关着时声音和高级选项照样能改；状态行一直在，说现在没有送
    assert "没有往" in card.state.text() and not card.voice.isHidden()
    assert card.output.isVisibleTo(card.advanced)         # 没有折叠起来
    assert not card.test_btn.isEnabled()
    card.switch.setChecked(True)
    assert not card.state.isHidden() and card.cable_row.isHidden()
    assert "正在送到 CABLE Input" in card.state.text() and card.test_btn.isEnabled()
    assert not card.trigger_row.isHidden()
    card.trigger_btn.click()
    assert card.ctx.settings.mode == "ptt" and card.trigger_row.isHidden()
    card.form.widgets["tts_volume"].setValue(0)
    assert card.ctx.settings.tts_volume == 0.05
    assert card.online_note.isHidden()
    card.ctx.settings.tts_engine = "fish"
    card.reload_choices()
    assert not card.online_note.isHidden() and "Fish Audio" in card.online_note.text()
    assert all(not w.isHidden() for w in card.fish_widgets + card.online_widgets)
    assert card.voice.isHidden() and card.edge_voice.isHidden()
    card.voice_form.widgets["tts_proxy_enabled"].setChecked(True)
    assert card.ctx.settings.tts_proxy == "http://127.0.0.1:7897"
    assert card.ctx.settings.translate_proxy == ""              # 两个开关各管各的
    monkeypatch.setattr(card.ctx.engine.tts, "status", ("no_cable", ""))
    card._tick()
    assert not card.cable_row.isHidden() and "虚拟声卡" in card.state.text()


def test_card_says_where_the_voice_is_played_for_me(card):
    """自己听的那一路放到哪了要写出来；找不到设备时直说，不能悄悄放到别处。"""
    card.ctx.settings.tts_enabled = True
    card._tick()
    assert "耳机 (USB Audio)" in card.listening.text()
    card.service.listening = ("missing", "拔掉的耳机")
    card._tick()
    assert "找不到" in card.listening.text() and "拔掉的耳机" in card.listening.text()
    card.service.listening = ("error", "")
    card._tick()
    assert "系统默认" in card.listening.text()
    card.service.listening = ("off", "")
    card._tick()
    assert card.listening.text() == "播放设备在「发送与悬浮条」页选。"
    card.service.status = ("no_listen", "拔掉的耳机")
    card._tick()
    assert "拔掉的耳机" in card.state.text()
    del card.service.status, card.service.listening
