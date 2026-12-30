"""Linux 上的全局热键和粘贴。键盘布局的换算哪都能跑；真按键的要有 X11，CI 里单独起一个虚拟屏幕。"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time

import pytest

from lcsay.linux import x11

T, V = ord("T"), ord("V")


def keymap(rows: dict[int, tuple[int, ...]]) -> x11.Keymap:
    first, width = min(rows), 6
    flat = [value for code in range(first, max(rows) + 1)
            for value in (*rows.get(code, ()), *[0] * width)[:width]]
    return x11.Keymap(first, width, tuple(flat))


def test_letters_follow_the_layout():
    french = keymap({24: (0x61, 0x41), 38: (0x71, 0x51), 10: (0x26, 0x31)})     # A、Q、1
    assert french.code_for_vk(ord("A")) == 24 and french.vk_for(24) == ord("A")
    assert french.code_for_vk(ord("1")) == 10 and french.vk_for(10) == ord("1")


def test_layout_without_latin_letters_uses_the_position():
    russian = keymap({28: (0x6C5, 0x6E5), 55: (0x6CD, 0x6ED)})
    assert russian.code_for_vk(T) == 28 and russian.vk_for(28) == T
    both = keymap({28: (0x6C5, 0x6E5, 0x74, 0x54)})             # 俄语 + 英语
    assert both.vk_for(28) == T


def test_a_key_that_would_register_as_another_one_is_refused():
    german = keymap({20: (0xDF, 0x3F), 61: (0x2D, 0x5F)})       # ß 在美式键盘的减号位置
    assert german.vk_for(61) == 0xBD and german.vk_for(20) == 0


def test_numpad_and_modifiers():
    pad = keymap({87: (0xFF9C, 0xFFB1)})
    assert pad.vk_for(87) == 0x61
    assert x11.x_modifiers(0x0001 | 0x0004) == x11.ALT | x11.SHIFT


# ---------------------------------------------------------------- 真按键

def _screen() -> bool:
    if sys.platform != "linux" or not os.environ.get("DISPLAY"):
        return False
    try:
        x11.Display().close()
        return True
    except OSError:
        return False


needs_x11 = pytest.mark.skipif(not _screen(), reason="没有 X11")


class Fingers:
    """像真键盘、鼠标一样按键。"""

    def __init__(self) -> None:
        self.display = x11.Display()

    def _send(self, kind: int, detail: int) -> None:
        assert not self.display._do(
            "test_fake_input", (x11._U8, kind), (x11._U8, detail), (x11._U32, 0),
            (x11._U32, self.display.root), (ctypes.c_int16, 0), (ctypes.c_int16, 0),
            (x11._U8, 0), library="libxcb-xtest.so.0")

    def key(self, name: str) -> int:
        special = {"shift": 0xFFE1, "alt": 0xFFE9, "ctrl": 0xFFE3, "numlock": 0xFF7F}
        keys = self.display.keymap()
        return keys.code_for(special[name]) if name in special else keys.code_for_vk(
            ord(name.upper()))

    def down(self, *names: str) -> None:
        for name in names:
            self._send(2, self.key(name))

    def up(self, *names: str) -> None:
        for name in names:
            self._send(3, self.key(name))

    def side_button(self, down: bool) -> None:
        self._send(4 if down else 5, 8)


@pytest.fixture
def fingers():
    hand = Fingers()
    yield hand
    hand.display.close()


@pytest.fixture
def listen():
    from lcsay.hotkey import HotkeyListener

    started = []

    def start(spec: str) -> list[str]:
        seen: list[str] = []
        listener = HotkeyListener(spec, lambda: seen.append("down"),
                                  on_release=lambda: seen.append("up"))
        listener.start()
        started.append(listener)
        listener.wait_ready()
        return seen

    yield start
    for listener in started:
        listener.stop()
        assert not listener.is_alive()


def _wait(check, seconds: float = 5.0) -> None:
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "等太久"
        time.sleep(0.02)


@needs_x11
def test_holding_counts_once_and_leaves_the_keyboard_alone(fingers, listen, qtbot):
    from PySide6.QtWidgets import QLineEdit

    box = QLineEdit()
    qtbot.addWidget(box)
    box.show()
    box.activateWindow()
    box.setFocus()
    qtbot.waitUntil(box.isActiveWindow, timeout=5000)
    seen = listen("shift+alt+t")
    fingers.down("shift", "alt", "t")
    fingers.up("alt", "shift")
    qtbot.wait(900)                             # 够系统重复好几次按下
    assert seen == ["down"]
    box.clear()
    fingers.down("w")
    fingers.up("w")
    qtbot.waitUntil(lambda: "w" in box.text(), timeout=3000)       # 按住说话时还能走路
    fingers.up("t")
    _wait(lambda: seen == ["down", "up"])


@needs_x11
def test_num_lock_does_not_matter_but_other_modifiers_do(fingers, listen):
    seen = listen("shift+alt+t")
    fingers.down("ctrl", "shift", "alt", "t")
    fingers.up("t", "alt", "shift", "ctrl")
    time.sleep(0.2)
    assert not seen
    fingers.down("numlock")
    fingers.up("numlock")
    try:
        fingers.down("shift", "alt", "t")
        fingers.up("t", "alt", "shift")
        _wait(lambda: seen == ["down", "up"])
    finally:
        fingers.down("numlock")
        fingers.up("numlock")


@needs_x11
def test_taken_hotkey_is_reported_and_freed(listen):
    from lcsay.hotkey import (
        ERROR_HOTKEY_ALREADY_REGISTERED,
        HotkeyError,
        HotkeyListener,
        is_free,
    )

    first = HotkeyListener("ctrl+alt+y", lambda: None)
    first.start()
    first.wait_ready()
    assert not is_free("ctrl+alt+y")
    with pytest.raises(HotkeyError) as caught:
        listen("ctrl+alt+y")
    assert caught.value.code == ERROR_HOTKEY_ALREADY_REGISTERED
    first.stop()
    assert is_free("ctrl+alt+y")


@needs_x11
def test_side_button(fingers, listen):
    seen = listen("mouse4")
    fingers.side_button(True)
    _wait(lambda: seen == ["down"])
    fingers.side_button(False)
    _wait(lambda: seen == ["down", "up"])


@needs_x11
def test_paste_lands_in_the_focused_window(qtbot):
    from PySide6.QtWidgets import QLineEdit

    from lcsay import outputs

    box = QLineEdit()
    qtbot.addWidget(box)
    box.show()
    box.activateWindow()
    box.setFocus()
    qtbot.waitUntil(box.isActiveWindow, timeout=5000)
    assert outputs.foreground_is_mine() and not outputs.held_modifier()
    done: list[bool] = []
    threading.Thread(target=lambda: done.append(
        outputs.paste_text("今天天气很好", delay_ms=20))).start()
    qtbot.waitUntil(lambda: bool(done), timeout=5000)
    assert done == [True]
    qtbot.waitUntil(lambda: box.text() == "今天天气很好", timeout=3000)


@needs_x11
def test_hotkey_follows_a_layout_change(fingers, listen):
    seen = listen("ctrl+alt+z")
    before = fingers.key("z")
    try:
        subprocess.run(["setxkbmap", "de"], check=True, timeout=10)
        _wait(lambda: fingers.key("z") != before)
        time.sleep(0.3)
        fingers.down("ctrl", "alt", "z")
        fingers.up("z", "alt", "ctrl")
        _wait(lambda: seen == ["down", "up"])
    finally:
        subprocess.run(["setxkbmap", "us"], check=False, timeout=10)
