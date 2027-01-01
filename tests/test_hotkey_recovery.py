"""热键被别的程序占着：对方让出来后自动补上，一批失败只说一次。"""

from __future__ import annotations

import pytest

from lcsay import hotkey
from lcsay.hotkey import ERROR_HOTKEY_ALREADY_REGISTERED, HotkeyError
from lcsay.settings import Settings
from lcsay.ui import hotkeys as module
from lcsay.ui.context import AppContext


class Listener:
    held: set = set()  # noqa: RUF012

    def __init__(self, spec, callback, hotkey_id=0, on_release=None):
        self.spec = spec

    def start(self):
        pass

    def wait_ready(self):
        if self.spec in Listener.held:
            raise HotkeyError("taken", spec=self.spec, owner="QQ",
                              code=ERROR_HOTKEY_ALREADY_REGISTERED)

    def stop(self):
        pass


@pytest.fixture
def keys(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    Listener.held = set()
    monkeypatch.setattr(module, "HotkeyListener", Listener)
    monkeypatch.setattr(module, "is_free", lambda spec: spec not in Listener.held)
    monkeypatch.setattr(module, "another_lcsay", lambda: False)
    ctx = AppContext(Settings())
    said: list = []
    ctx.status.connect(said.append)
    found = module.HotkeyController(ctx, parent=ctx)
    found.said = said
    yield found
    found.stop_all()


def test_comes_back_when_the_other_program_quits(keys):
    s = keys.ctx.settings
    Listener.held = {s.hotkey, s.type_hotkey}
    keys.register_all()
    assert set(keys.waiting) == {"hotkey", "type_hotkey"} and keys._retry.isActive()
    assert len(keys.said) == 1                   # 两个失败，只提示一次
    keys._try_waiting()
    assert set(keys.waiting) == {"hotkey", "type_hotkey"} and len(keys.said) == 1
    Listener.held = {s.type_hotkey}
    keys._try_waiting()
    assert "hotkey" in keys.listeners and keys.notes["hotkey"][1] is True
    assert set(keys.waiting) == {"type_hotkey"} and keys._retry.isActive()
    Listener.held = set()
    keys._try_waiting()
    assert not keys.waiting and not keys._retry.isActive() and len(keys.said) == 3


def test_another_lcsay_is_named(keys, monkeypatch):
    s = keys.ctx.settings
    monkeypatch.setattr(module, "another_lcsay", lambda: True)
    Listener.held = {s.hotkey, s.type_hotkey}
    keys.register_all()
    assert len(keys.said) == 1 and "LCSAY" in keys.said[0]


def test_sound_keys_come_back_too(keys):
    keys.ctx.settings.soundpad_items = [{"id": "a", "name": "A", "hotkey": "ctrl+alt+1"}]
    Listener.held = {"ctrl+alt+1"}
    keys.register_all()
    assert "sound:a" in keys.waiting
    Listener.held = set()
    keys._try_waiting()
    assert "sound:a" in keys.listeners and not keys.waiting


def test_changing_the_key_stops_waiting_for_the_old_one(keys):
    s = keys.ctx.settings
    Listener.held = {s.hotkey}
    keys.register_all()
    s.hotkey = "ctrl+alt+j"
    keys.register_all()
    assert not keys.waiting and "hotkey" in keys.listeners


def test_optional_key_turned_off_is_not_waited_for(keys):
    s = keys.ctx.settings
    s.tts_enabled = True
    Listener.held = {s.tts_stop_hotkey}
    keys.register_all()
    assert "tts_stop_hotkey" in keys.waiting
    s.tts_enabled = False
    keys.sync_optional("tts_stop_hotkey")
    assert "tts_stop_hotkey" not in keys.waiting


def test_who_else_is_running():
    import os

    mine = {os.getpid(): "lcsay.exe", os.getppid(): "lcsay.exe"}
    assert not hotkey.another_lcsay(mine)        # 单文件版自己就有两个进程
    assert hotkey.another_lcsay({**mine, 999_999_999: "lcsay.exe"})
    assert hotkey.is_free("mouse4")
