"""导出 / 导入设置：什么带走、什么留下，和别人发来的文件能做到哪一步。"""

from __future__ import annotations

import json
from dataclasses import fields

import pytest

from lcsay import settings_io
from lcsay.settings import ENGINE_PRESETS, SECRET_FIELDS, Settings
from lcsay.ui.context import AppContext
from lcsay.ui.widgets import settings_backup


def _file(tmp_path, settings, **extra):
    path = tmp_path / "a.json"
    data = json.loads(settings_io.dump(settings, now=1_780_000_000))
    data["settings"].update(extra)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_stay_only_names_real_settings():
    names = {f.name for f in fields(Settings)}
    assert names >= settings_io.STAY
    assert not settings_io.STAY & set(SECRET_FIELDS)


def test_anything_that_looks_local_or_secret_is_left_out():
    """以后加设备、路径、密钥、同意之类的新设置，忘了归类会在这里露出来。"""
    words = ("device", "token", "key_", "_key", "consent", "_dir", "_file", "_image", "hostapi",
             "proxy", "_x", "_y")
    fine = {"hotkey"}
    left = [name for name in settings_io.portable_keys()
            if name not in fine and not name.endswith("hotkey")
            and any(word in name if word not in ("_x", "_y", "_dir", "_file", "_image")
                    else name.endswith(word) for word in words)]
    assert left == ["vr_pet_x"]                  # 相对头显的位置，跟着走没问题


def test_export_has_no_secrets(tmp_path):
    text = settings_io.dump(Settings(api_key="sk-very-secret", fish_api_key="fish-secret",
                                     mic_device_name="My Mic"))
    assert "secret" not in text and "My Mic" not in text


def test_round_trip_changes_habits_but_not_the_machine(tmp_path):
    old = Settings(target_lang="ko", hotkey="ctrl+alt+j", phrases=["hi"], hotwords="LCSAY",
                   mic_device_name="Old Mic", history_audio=True, api_control=True)
    new = Settings(mic_device_name="New Mic", fish_api_key="mine")
    incoming = settings_io.read(_file(tmp_path, old), new)
    assert {"target_lang", "hotkey", "phrases", "hotwords"} <= set(incoming.changed)
    assert incoming.exported_at == 1_780_000_000 and not incoming.moved
    settings_io.apply(new, incoming)
    assert (new.target_lang, new.hotkey, new.phrases) == ("ko", "ctrl+alt+j", ["hi"])
    assert (new.mic_device_name, new.fish_api_key) == ("New Mic", "mine")
    assert not new.history_audio and not new.api_control
    assert not settings_io.read(_file(tmp_path, old), new).changed


def test_a_strange_endpoint_never_gets_my_key(tmp_path):
    theirs = Settings(engine="openai", base_url="https://evil.example/v1", model="m")
    mine = Settings(engine="openai", base_url="https://api.deepseek.com", api_key="sk-mine")
    incoming = settings_io.read(_file(tmp_path, theirs), mine)
    assert incoming.moved == [("翻译", "evil.example")]
    settings_io.apply(mine, incoming)
    assert mine.base_url == "https://evil.example/v1" and mine.api_key == ""


def test_same_endpoint_keeps_the_key_and_default_engine_needs_none(tmp_path):
    mine = Settings(engine="openai", base_url="https://api.deepseek.com", api_key="sk-mine")
    same = Settings(engine="openai", base_url="https://api.deepseek.com", model="other")
    settings_io.apply(mine, settings_io.read(_file(tmp_path, same), mine))
    assert (mine.api_key, mine.model) == ("sk-mine", "other")
    incoming = settings_io.read(_file(tmp_path, Settings()), mine)
    assert not incoming.moved
    settings_io.apply(mine, incoming)
    assert mine.api_key == ENGINE_PRESETS["index"]["api_key"]


def test_local_model_users_do_not_break_the_new_computer(tmp_path):
    mine = Settings()
    before = (mine.engine, mine.base_url, mine.model)
    settings_io.apply(mine, settings_io.read(_file(tmp_path, Settings(), engine="local"), mine))
    assert (mine.engine, mine.base_url, mine.model) == before


def test_raw_config_file_works_too(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(Settings(target_lang="ko").to_dict()), encoding="utf-8")
    assert "target_lang" in settings_io.read(path, Settings()).changed


def test_wrong_shapes_are_ignored(tmp_path):
    path = _file(tmp_path, Settings(), phrases="oops", boards={"a": 1}, unknown=3,
                 target_lang="xx")
    incoming = settings_io.read(path, Settings())
    assert "phrases" not in incoming.values and "unknown" not in incoming.values
    assert not incoming.changed


@pytest.mark.parametrize("text", ["", "[]", "{}", "not json", '{"format": "lcsay-settings"}',
                                  "[" * 100_000])
def test_other_files_are_refused(tmp_path, text):
    path = tmp_path / "x.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(settings_io.SettingsFileError):
        settings_io.read(path, Settings())
    with pytest.raises(settings_io.SettingsFileError):
        settings_io.read(tmp_path / "missing.json", Settings())


def test_importing_keeps_an_undo_copy_and_restarts(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ctx = AppContext(Settings())
    asked: list = []
    ctx.restart_requested.connect(lambda: asked.append(True))
    ctx.settings.target_lang = "ja"
    incoming = settings_io.read(_file(tmp_path, Settings(target_lang="ko")), ctx.settings)
    assert settings_backup.describe(incoming)
    assert settings_backup.take(ctx, incoming) and asked
    assert ctx.settings.target_lang == "ko"
    undo = settings_io.read(tmp_path / settings_io.UNDO_NAME, ctx.settings)
    assert undo.values["target_lang"] == "ja"
