"""热键：录制翻译、占用者推断、失败文案（不注册真热键，纯逻辑）。"""

from __future__ import annotations

import pytest

from lcsay import i18n
from lcsay.hotkey import (
    bare_key_allowed,
    canonical,
    format_hotkey,
    is_modifier_keysym,
    key_from_keysym,
    modifiers_from_state,
    occupied_message,
    owner_of,
)


@pytest.fixture(autouse=True)
def _chinese():
    i18n.set_language("zh")
    yield
    i18n.set_language("zh")


@pytest.mark.parametrize("state, expected", [
    (0x0004, "ctrl"),
    (0x0008, "alt"),
    (0x0001, "shift"),
    (0x0040, "win"),
    (0x0004 | 0x0008, "ctrl+alt"),
    (0x0004 | 0x0008 | 0x0001, "ctrl+alt+shift"),
    (0x20000, "alt"),            # 部分 Tk 版本把 Alt 放在这一位
    (0, ""),
])
def test_modifiers_from_state(state, expected):
    assert modifiers_from_state(state) == expected


@pytest.mark.parametrize("keysym, expected", [
    ("t", "t"),
    ("T", "t"),
    ("7", "7"),
    ("F5", "f5"),
    ("F24", "f24"),
    ("space", "space"),
    ("Return", "enter"),
    ("Prior", "prior"),
    ("Delete", "delete"),
])
def test_key_from_keysym(keysym, expected):
    assert key_from_keysym(keysym) == expected


def test_modifier_keysyems_are_skipped_while_recording():
    for keysym in ("Control_L", "Shift_R", "Alt_L", "Super_L"):
        assert is_modifier_keysym(keysym)
        assert key_from_keysym(keysym) is None


def test_unknown_keys_fall_back_to_virtual_key_code():
    assert key_from_keysym("comma", 188) == "0xbc"
    assert key_from_keysym("comma") is None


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
