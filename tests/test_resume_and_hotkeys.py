"""扬声器开关记得住；热键重复时如实说没生效；同声传译有开关热键。"""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import ClassVar

import pytest

from lcsay.hotkey import canonical, format_hotkey
from lcsay.settings import Settings

pytest.importorskip("PySide6")

from lcsay.ui.context import AppContext
from lcsay.ui.controllers import SpeakerController
from lcsay.ui.hotkeys import HotkeyController


def _speaker(qtbot, tmp_path, monkeypatch, running=False, ok=True):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ctx = AppContext(Settings())
    state = {"on": running}

    def begin():
        state["on"] = ok
        return {"ok": ok}

    def end():
        state["on"] = False
        return {"ok": True}

    ctx.engine = SimpleNamespace(speaker_active=lambda: state["on"],
                                 begin_speaker=begin, end_speaker=end)
    posted: list = []
    ctx.bridge.post = lambda name, payload=None: posted.append((name, payload or {}))
    speaker = SpeakerController(ctx, parent=ctx)

    def settle():
        for thread in threading.enumerate():
            if thread.name in ("speaker-channel", "toggle-speaker"):
                thread.join(timeout=5)
        while posted:
            speaker._on_event(*posted.pop(0))

    return ctx, speaker, settle


def test_turning_on_is_remembered(qtbot, tmp_path, monkeypatch):
    ctx, speaker, settle = _speaker(qtbot, tmp_path, monkeypatch)
    speaker.set_enabled(True)
    settle()
    assert ctx.settings.speaker_enabled and ctx.settings.speaker_resume


@pytest.mark.parametrize("how", ["switch", "hotkey"])
def test_user_turning_off_is_remembered(qtbot, tmp_path, monkeypatch, how):
    ctx, speaker, settle = _speaker(qtbot, tmp_path, monkeypatch, running=True)
    ctx.settings.speaker_enabled = ctx.settings.speaker_resume = True
    speaker.set_enabled(False) if how == "switch" else speaker.toggle()
    settle()
    assert not ctx.settings.speaker_enabled and not ctx.settings.speaker_resume


def test_failed_start_keeps_the_wish(qtbot, tmp_path, monkeypatch):
    """启动时设备一时打不开：开关显示关，但下次启动还要再接。"""
    ctx, speaker, settle = _speaker(qtbot, tmp_path, monkeypatch, ok=False)
    ctx.settings.speaker_resume = True
    speaker.set_enabled(True, quiet=True)
    settle()
    assert not ctx.settings.speaker_enabled and ctx.settings.speaker_resume


class _FakeListener:
    made: ClassVar[list] = []

    def __init__(self, spec, callback, hotkey_id=0xB001, on_release=None):
        self.spec, self.callback, self.stopped = spec, callback, False
        _FakeListener.made.append(self)

    def start(self):
        pass

    def wait_ready(self):
        pass

    def stop(self):
        self.stopped = True


def _hotkeys(qtbot, tmp_path, monkeypatch, **settings):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr("lcsay.ui.hotkeys.HotkeyListener", _FakeListener)
    _FakeListener.made = []
    ctx = AppContext(Settings(**settings))
    return ctx, HotkeyController(ctx, parent=ctx)


def test_duplicate_is_reported_and_stale_note_dropped(qtbot, tmp_path, monkeypatch):
    ctx, keys = _hotkeys(qtbot, tmp_path, monkeypatch)
    keys.register_all()
    assert keys.notes["speaker_hotkey"][1] is True
    ctx.settings.speaker_hotkey = ctx.settings.hotkey
    keys.register_all()
    assert keys.notes["speaker_hotkey"][1] is False
    assert "speaker_hotkey" not in keys.listeners


def test_tts_toggle_registered_even_when_tts_off(qtbot, tmp_path, monkeypatch):
    _ctx, keys = _hotkeys(qtbot, tmp_path, monkeypatch)
    keys.register_all()
    assert "tts_toggle_hotkey" in keys.listeners
    assert "tts_stop_hotkey" not in keys.listeners


def test_sync_tts_stop_leaves_other_listeners_alone(qtbot, tmp_path, monkeypatch):
    ctx, keys = _hotkeys(qtbot, tmp_path, monkeypatch)
    keys.register_all()
    main = keys.listeners["hotkey"]
    ctx.settings.tts_enabled = True
    keys.sync_optional("tts_stop_hotkey")
    assert "tts_stop_hotkey" in keys.listeners and keys.listeners["hotkey"] is main
    ctx.settings.tts_enabled = False
    keys.sync_optional("tts_stop_hotkey")
    assert "tts_stop_hotkey" not in keys.listeners and not main.stopped


def test_super_is_win_and_punctuation_has_a_name():
    assert canonical("super+t") == "win+t"
    assert format_hotkey("ctrl+0xba") == "Ctrl+;"
