"""热键：录制翻译、占用者推断、失败文案（不注册真热键，纯逻辑）。"""

from __future__ import annotations

import sys

import pytest
from PySide6.QtCore import Qt

from lcsay import i18n
from lcsay.hotkey import (
    bare_key_allowed,
    canonical,
    format_hotkey,
    occupied_message,
    owner_of,
    parse_hotkey,
)
from lcsay.ui.hotkeys import key_from_vk, modifiers_from_qt


@pytest.fixture(autouse=True)
def _chinese():
    i18n.set_language("zh")
    yield
    i18n.set_language("zh")


@pytest.mark.parametrize("mods, expected", [
    (Qt.KeyboardModifier.ControlModifier, "ctrl"),
    (Qt.KeyboardModifier.AltModifier, "alt"),
    (Qt.KeyboardModifier.ShiftModifier, "shift"),
    (Qt.KeyboardModifier.MetaModifier, "win"),
    (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier, "ctrl+alt"),
    (Qt.KeyboardModifier.NoModifier, ""),
])
def test_modifiers_from_qt(mods, expected):
    assert modifiers_from_qt(mods) == expected


@pytest.mark.parametrize("vk, expected", [
    (0x54, "t"),
    (0x37, "7"),
    (0x74, "f5"),
    (0x87, "f24"),
    (0x20, "space"),
    (0x0D, "enter"),
    (0x21, "prior"),
    (0x2E, "delete"),
    (0xBC, "0xbc"),          # 标点：认不出名字就退回虚拟键码
])
def test_key_from_vk(vk, expected):
    assert key_from_vk(vk) == expected
    parse_hotkey(f"ctrl+{expected}")             # 录出来的写法一定能注册


def test_modifier_keys_are_skipped_while_recording():
    for vk in (0x10, 0x11, 0x12, 0x5B, 0xA0, 0xA3, 0):
        assert key_from_vk(vk) is None


def test_mouse_side_buttons_parse_and_may_be_bare():
    from lcsay.hotkey import format_hotkey, parse_hotkey

    assert parse_hotkey("mouse4") == (0, 0x05)
    assert format_hotkey("shift+mouse5") == "Shift+Mouse5"
    assert bare_key_allowed("mouse4")


@pytest.mark.skipif(sys.platform != "win32", reason="Linux 的在 test_linux_keys.py")
def test_mouse_listener_reports_press_and_release(monkeypatch):
    import threading

    from lcsay.hotkey import HotkeyListener

    states = iter([False, False, True, True, False])
    seen: list[str] = []
    done = threading.Event()
    listener = HotkeyListener("mouse4", lambda: seen.append("down"),
                              on_release=lambda: (seen.append("up"), done.set()))
    monkeypatch.setattr(listener, "_down",
                        lambda vk: next(states, False) if vk == 0x05 else False)
    listener.start()
    listener.wait_ready()
    assert done.wait(3)
    listener.stop()
    assert seen[:2] == ["down", "up"]


def test_hold_to_talk_begins_and_ends_in_order():
    import time

    from lcsay.ui.hold import HoldToTalk

    calls: list[str] = []

    class Engine:
        phase = "ready"

        def begin(self):
            time.sleep(0.1)                     # 松手比启动快
            calls.append("begin")
            return {"ok": True}

        def end(self):
            calls.append("end")
            return {"ok": True}

    hold = HoldToTalk(Engine(), lambda *_a: None)
    hold.set(True)
    time.sleep(0.03)
    hold.set(False)
    deadline = time.time() + 3
    while len(calls) < 2 and time.time() < deadline:
        time.sleep(0.02)
    assert calls == ["begin", "end"]


def test_bare_keys_only_allowed_for_function_keys():
    assert bare_key_allowed("f1") and bare_key_allowed("F12")
    assert not bare_key_allowed("t")
    assert not bare_key_allowed("space")


def test_canonical_normalises_order_and_case():
    """同一组修饰键只有一种写法：Ctrl → Shift → Alt → Win。

    以前 Alt 在 Shift 前面，于是同一组键录出来是 `alt+shift+t`、默认值是
    `shift+alt+t`，界面上看着像两个不同的热键。
    """
    assert canonical("Shift+Alt+T") == canonical("alt+shift+t") == "shift+alt+t"
    assert canonical("Control+alt+a") == "ctrl+alt+a"
    assert canonical("Alt+Ctrl+Shift+Win+T") == "ctrl+shift+alt+win+t"
    assert format_hotkey("alt+shift+t") == "Shift+Alt+T"
    assert format_hotkey("shift+alt+t") == format_hotkey("alt+shift+t")


def test_system_reserved_combo_blames_windows():
    assert owner_of("win+l") == "Windows 系统"
    assert owner_of("ctrl+shift+esc") == "Windows 系统"


def test_named_app_only_when_its_process_is_running():
    assert owner_of("alt+a", {"wechat.exe", "explorer.exe"}) == "微信"
    # 微信没在跑就不能冤枉它
    assert owner_of("alt+a", {"qq.exe"}) == "其它程序"
    assert owner_of("f1", {"snipaste.exe"}) == "Snipaste"


def test_occupied_message_mentions_who_holds_it():
    message = occupied_message("alt+a", 1409, {"weixin.exe"})
    assert "微信" in message and "占用" in message
    assert "Alt+A" in message


def test_other_error_codes_keep_the_code():
    message = occupied_message("ctrl+alt+k", 5, set())
    assert "5" in message and "ctrl+alt+k".upper() in message.upper()
