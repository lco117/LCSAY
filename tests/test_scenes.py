"""场景：存一套设置、整套切换、改动不自动存，以及各个入口。"""

from __future__ import annotations

import json

import pytest

from lcsay import scenes
from lcsay.diagnostics import redact_settings
from lcsay.settings import SECRET_FIELDS, Settings

pytest.importorskip("PySide6")

from lcsay.i18n import current_language, set_language
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers

RULE = {"where": "src", "find": "a", "action": "replace", "text": "b"}


# ---------- 数据 ----------
def test_keys_exist_and_leave_shared_settings_alone():
    s = Settings()
    assert len(set(scenes.SCENE_KEYS)) == len(scenes.SCENE_KEYS)
    assert all(hasattr(s, key) for key in scenes.SCENE_KEYS)
    shared = {*SECRET_FIELDS, "mic_device", "speaker_device_name", "tts_output", "hotkey", "mode",
              "engine", "hotwords", "phrases", "theme", "asr_backend", "tts_echo_suppress"}
    assert not shared & set(scenes.SCENE_KEYS)


def test_saved_scenes_survive_the_config_file():
    s = Settings(target_lang="en", rules=[RULE], tts_rate=1.3)
    s.scenes = [scenes.create("English", s)]
    s.scene_current = s.scenes[0]["id"]
    back = Settings.from_dict(json.loads(json.dumps(s.to_storage_dict())))
    assert back.scenes == s.scenes and back.scene_current == s.scene_current
    assert scenes.differing(back.scenes[0], back) == []


def test_broken_scenes_are_dropped():
    good = {"id": "a", "name": " 日语 ", "values": {"target_lang": "ja", "api_key": "x"}}
    s = Settings.from_dict({"scenes": [good, dict(good), {"id": "b"}, 3, {"name": "x"}],
                            "scene_current": "gone"})
    assert s.scenes == [{"id": "a", "name": "日语", "values": {"target_lang": "ja"}}]
    assert s.scene_current == ""
    assert Settings.from_dict({"scenes": "junk"}).scenes == []


def test_scene_from_an_older_version_is_not_modified():
    """以后加了新字段，老场景里没有它：不算改动。"""
    assert scenes.differing({"values": {"target_lang": "ja"}}, Settings(tts_rate=2.0)) == []


def test_diagnostics_hide_scene_and_rule_texts():
    s = Settings(rules=[RULE])
    s.scenes = [scenes.create("和小明", s)]
    out = redact_settings(s.to_dict())
    assert out["scenes"] == "<1 条>" and out["rules"] == "<1 条>"


# ---------- 升级：「只朗读原话」按钮没了 ----------
READING = {"translate_enabled": False, "tts_enabled": True, "tts_target_lang": "",
           "tts_learning_mode": False}
BEFORE = {"translate_enabled": True, "tts_enabled": False, "tts_target_lang": "ja",
          "tts_learning_mode": True}


def test_upgrade_leaves_readback_mode():
    s = Settings.from_dict({**READING, "tts_readback_restore": BEFORE})
    assert {key: getattr(s, key) for key in BEFORE} == BEFORE
    assert s.scenes == [] and "tts_readback_restore" not in s.to_dict()


@pytest.mark.parametrize("data", [
    {**READING, "tts_readback_restore": {}},                            # 自己配成这样的
    {**READING, "tts_rate": 1.5, "tts_target_lang": "en", "tts_readback_restore": BEFORE},
])
def test_upgrade_keeps_settings_the_user_chose(data):
    s = Settings.from_dict(data)
    assert not s.translate_enabled and s.tts_enabled


# ---------- 切换 ----------
class Tts:
    status = ("ok", "CABLE Input")
    listening = ("off", "")

    def __init__(self):
        self.synced = 0

    def sync(self):
        self.synced += 1

    def apply_volume(self):
        pass


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(ui_lang="zh"))
    ensure_controllers(context)
    yield context
    set_language(previous)


def _two(ctx):
    """日语（朗读）与英语（不朗读、带规则），停在英语。"""
    s = ctx.settings
    s.target_lang, s.tts_enabled = "ja", True
    assert ctx.scenes.save_as("日语")
    s.target_lang, s.tts_enabled, s.rules = "en", False, [RULE]
    assert ctx.scenes.save_as("英语")
    return [item["id"] for item in ctx.scenes.items]


def test_starts_empty_and_first_save_creates_the_first_scene(ctx):
    assert ctx.scenes.items == [] and ctx.scenes.current is None and not ctx.scenes.modified
    assert ctx.scenes.save_as("日语")
    assert ctx.scenes.current["name"] == "日语" and not ctx.scenes.modified
    assert not ctx.scenes.save_as(" 日语 ") and not ctx.scenes.save_as("  ")
    assert len(ctx.scenes.items) == 1


def test_switch_changes_everything_and_drops_unsaved_changes(ctx):
    ja, en = _two(ctx)
    s = ctx.settings
    s.tts_rate = 2.0                                      # 改了没点更新
    s.hotkey = "ctrl+alt+k"                               # 共用的设置
    assert ctx.scenes.modified
    said: list[str] = []
    ctx.status.connect(said.append)
    ctx.scenes.switch(ja)
    assert (s.target_lang, s.tts_enabled, s.rules, s.tts_rate) == ("ja", True, [], 1.0)
    assert s.hotkey == "ctrl+alt+k" and not ctx.scenes.modified
    assert said[-1] == "已切到「日语」：语言 · 朗读 · 规则"
    ctx.scenes.switch(en)
    assert s.tts_rate == 1.0 and s.rules == [RULE]


def test_changes_wait_for_update_or_revert(ctx):
    ja, _en = _two(ctx)
    ctx.scenes.switch(ja)
    s = ctx.settings
    s.target_lang = "ko"
    ctx.scenes.revert()
    assert s.target_lang == "ja"
    s.target_lang = "ko"
    ctx.scenes.update()
    assert not ctx.scenes.modified and ctx.scenes.current["values"]["target_lang"] == "ko"


def test_stored_rules_are_not_shared_with_live_ones(ctx):
    _ja, en = _two(ctx)
    ctx.settings.rules[0]["text"] = "changed"
    assert scenes.find(ctx.scenes.items, en)["values"]["rules"][0]["text"] == "b"
    ctx.scenes.revert()
    ctx.settings.rules[0]["text"] = "again"
    assert scenes.find(ctx.scenes.items, en)["values"]["rules"][0]["text"] == "b"


def test_running_parts_follow(ctx, monkeypatch):
    ja, _en = _two(ctx)
    tts = Tts()
    ctx.engine = type("Engine", (), {"tts": tts})()
    asked: list[bool] = []
    monkeypatch.setattr(ctx.speaker, "set_enabled", lambda on, quiet=False: asked.append(on))
    ctx.settings.speaker_resume = True
    ctx.scenes.switch(ja)
    assert tts.synced == 1 and asked == [False]


def test_auto_paste_is_pointed_out(ctx):
    ctx.settings.clipboard_enabled = ctx.settings.clipboard_auto_paste = True
    ctx.scenes.save_as("打字")
    assert "自动粘贴已打开" in ctx.scenes.switch(ctx.settings.scene_current)


def test_next_cycles_and_tells_the_overlay(ctx):
    notes: list[str] = []
    ctx.bridge.engine_event.connect(
        lambda name, data: notes.append(data["text"]) if name == "overlay_note" else None)
    ctx.scenes.next()                                     # 一个都没有：不出错
    ctx.scenes.save_as("日语")
    ctx.settings.target_lang = "fr"
    ctx.scenes.next()
    assert ctx.settings.target_lang == "fr"               # 只有一个：不冲掉没更新的改动
    ctx.scenes.save_as("法语")
    ctx.bridge.engine_event.emit("scene_next", {})
    assert ctx.scenes.current["name"] == "日语"


def test_manage(ctx):
    ja, en = _two(ctx)
    assert ctx.scenes.rename(ja, "日本朋友") and not ctx.scenes.rename(ja, "英语")
    ctx.scenes.move(en, -1)
    ctx.scenes.move(en, -1)                               # 已经在最左边
    assert [item["name"] for item in ctx.scenes.items] == ["英语", "日本朋友"]
    ctx.scenes.delete(en)
    assert ctx.scenes.current is None and ctx.settings.target_lang == "en"   # 设置不动


# ---------- 入口 ----------
def test_hotkey_only_taken_while_there_are_scenes(ctx, monkeypatch):
    from lcsay.ui import hotkeys

    class Listener:
        def __init__(self, *_args, **_kw):
            pass

        start = stop = wait_ready = lambda self: None

    monkeypatch.setattr(hotkeys, "HotkeyListener", Listener)
    ctx.hotkeys.register_all()
    assert "scene_hotkey" not in ctx.hotkeys.listeners
    assert ctx.hotkeys.notes["scene_hotkey"] == ("存了场景后生效", None)
    ctx.scenes.save_as("日语")
    assert "scene_hotkey" in ctx.hotkeys.listeners
    ctx.scenes.delete(ctx.settings.scene_current)
    assert "scene_hotkey" not in ctx.hotkeys.listeners


def test_every_vr_action_has_a_way_to_run():
    from lcsay.ui.vr.controller import ACTION_EVENTS
    from lcsay.vr.shortcuts import ACTIONS

    assert {key for key, _label in ACTIONS} == {*ACTION_EVENTS, "ocr", "window"}


def _home(qtbot, ctx):
    from lcsay.ui.main_window import MainWindow

    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.resize(1200, 800)
    win.show()
    return win, win.current_page.scene_bar


def test_home_bar_from_nothing_to_modified(qtbot, ctx):
    win, bar = _home(qtbot, ctx)
    assert bar.add_btn.text() == "＋ 把当前设置存为场景" and bar.manage.isHidden()
    bar.add_btn.click()
    from PySide6.QtWidgets import QLineEdit

    edit = ctx.host.card.findChild(QLineEdit)
    assert edit.text() == "日语"                           # 默认名字跟目标语言走
    edit.setText("  ")
    ctx.host._on_enter()
    assert ctx.host.active and ctx.scenes.items == []     # 没名字存不了
    edit.setText("日本朋友")
    ctx.host._on_enter()
    assert not ctx.host.active
    (chip,) = bar.chips.values()
    assert chip.isChecked() and chip.text() == "日本朋友" and bar.update_btn.isHidden()
    ctx.settings.target_lang = "en"
    ctx.settings_changed.emit("target_lang")
    (chip,) = bar.chips.values()
    assert chip.text() == "日本朋友 · 已改动" and not bar.update_btn.isHidden()
    bar.revert_btn.click()
    assert ctx.settings.target_lang == "ja" and bar.revert_btn.isHidden()
    assert win.current_page.mic_card.target.currentData() == "ja"
    win.allow_close()


def test_home_bar_keeps_one_row_and_the_current_scene_visible(qtbot, ctx):
    win, bar = _home(qtbot, ctx)
    for number in range(scenes.LIMIT):
        assert ctx.scenes.save_as(f"和朋友一起玩的场景 {number}")
    assert not bar.add_btn.isEnabled() and not ctx.scenes.save_as("再来一个")
    win.resize(win.minimumSize())
    qtbot.wait(20)
    assert not bar.more.isHidden() and bar.height() < 40
    assert not bar.chips[ctx.settings.scene_current].isHidden()
    assert bar.childrenRect().right() <= bar.width()
    win.allow_close()


def test_pages_show_the_new_scene(qtbot, ctx):
    ja, en = _two(ctx)
    win, _bar = _home(qtbot, ctx)
    win.show_page_key("hotwords")
    rules = win.current_page.rules_card
    assert len(rules.rows) == 1 and "英语" in rules.scene_note.text()
    win.show_page_key("translate")
    translate = win.current_page
    ctx.scenes.switch(ja)
    assert rules.rows == [] and "日语" in rules.scene_note.text()
    assert translate.target_combo.currentData() == "ja"
    ctx.scenes.switch(en)
    assert len(rules.rows) == 1 and not ctx.scenes.modified     # 重排界面不会反过来改设置
    win.allow_close()


def test_tray_lists_scenes(qtbot, ctx, monkeypatch):
    from PySide6.QtWidgets import QSystemTrayIcon

    from lcsay.ui.tray import TrayController

    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    win, _bar = _home(qtbot, ctx)
    tray = TrayController(ctx, win, lambda: None, lambda: None)
    assert tray.start()
    assert not tray.scene_menu.menuAction().isVisible()       # 一个场景都没有就不出现
    _two(ctx)
    tray.refresh_labels()
    ja, en = tray.scene_menu.actions()
    assert (ja.text(), ja.isChecked(), en.isChecked()) == ("日语", False, True)
    ja.trigger()
    assert ctx.settings.target_lang == "ja"
    tray.stop()
    win.allow_close()


def test_overlay_shows_the_note_for_a_moment(qtbot, ctx, monkeypatch):
    from lcsay.ui import overlay_bar

    now = [100.0]
    monkeypatch.setattr(overlay_bar.time, "monotonic", lambda: now[0])
    driver = overlay_bar.OverlayDriver(ctx, on_open_settings=lambda: None)
    ctx.bridge.engine_event.emit("overlay_note", {"text": "已切到「日语」"})
    assert driver.bar.visible and driver.bar._caption[0] == "已切到「日语」"
    now[0] += 1.0
    driver.on_state({"phase": "idle"})
    assert driver.bar.visible
    now[0] += 3.0
    driver.on_state({"phase": "idle"})
    assert not driver.bar.visible
    driver.close()


def test_vr_bar_shows_the_note(qtbot, ctx):
    from lcsay.ui.vr.bar import VrBar

    ctx.settings.vr_enabled = True
    now = [0.0]
    bar = VrBar(ctx)
    bar.clock = lambda: now[0]
    ctx.bridge.engine_event.emit("overlay_note", {"text": "已切到「日语」"})
    now[0] = 1.0
    bar.on_state({"phase": "idle"})
    assert bar.visible and bar.take_image() is not None
    now[0] = 4.0
    bar.on_state({"phase": "idle"})
    assert not bar.visible
