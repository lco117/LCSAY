"""反复抓同一扇窗口：画布留着用，换了大小才重建。"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

if sys.platform != "win32":
    pytest.skip("只在 Windows 上抓窗口", allow_module_level=True)

from lcsay import screen
from lcsay.screen import WindowGrabber


def test_the_canvas_is_reused_until_the_size_changes():
    grabber = WindowGrabber()
    try:
        assert grabber._canvas(64, 32)
        first, bitmap = grabber._view, grabber._bitmap
        assert first.shape == (32, 64, 4)
        assert grabber._canvas(64, 32) and grabber._bitmap == bitmap and grabber._view is first
        assert grabber._canvas(40, 20) and grabber._view.shape == (20, 40, 4)
    finally:
        grabber.close()
    assert grabber._bitmap is None and grabber._view.size == 0


def test_a_window_that_is_gone_gives_nothing():
    grabber = WindowGrabber()
    assert grabber.grab(0) is None
    grabber.close()


class _Desktop:
    """假桌面：5 号窗口 640×480。`screen` / `window`：从屏幕抄、向窗口要时画不画得出东西。"""

    def __init__(self, monkeypatch, *, front=True, at=(0, 0), hung=False,
                 screen_draws=True, window_draws=True):
        self.asked: list[str] = []
        self.grabber = WindowGrabber()
        real = self.grabber._gdi32

        def client(_hwnd, rect):
            rect._obj.right, rect._obj.bottom = 640, 480
            return 1

        def corner(_hwnd, point):
            point._obj.x, point._obj.y = at
            return 1

        def draws(how, works):
            def draw(*_args):
                self.asked.append(how)
                if works:
                    self.grabber._view[:240] = 200
                return 1                        # 说画了：画没画得看画布
            return draw

        class Gdi:
            BitBlt = staticmethod(draws("屏幕", screen_draws))

            def __getattr__(self, name):
                return getattr(real, name)

        self.grabber._gdi32 = Gdi()
        self.grabber._user32 = SimpleNamespace(
            GetClientRect=client, ClientToScreen=corner, IsHungAppWindow=lambda _h: hung,
            GetForegroundWindow=lambda: 5 if front else 6, GetDC=lambda _h: 1,
            ReleaseDC=lambda _h, _dc: 1, PrintWindow=draws("窗口", window_draws))
        monkeypatch.setattr(screen, "virtual_screen", lambda: (0, 0, 1920, 1080))


@pytest.mark.parametrize("desktop, asked, how", [
    ({}, ["屏幕"], "抄屏幕"),                              # 在最前面：不打扰游戏
    ({"front": False}, ["窗口"], "向窗口要"),               # 被挡着：向它要自己的画面
    ({"at": (1500, 0)}, ["窗口"], "向窗口要"),              # 有一截在屏幕外
    ({"screen_draws": False}, ["屏幕", "窗口"], "向窗口要"),
    ({"front": False, "window_draws": False}, ["窗口"], ""),
    ({"front": False, "hung": True}, [], ""),              # 卡住了：问了会一直等
])
def test_the_screen_is_copied_when_the_window_is_in_front(monkeypatch, desktop, asked, how):
    fake = _Desktop(monkeypatch, **desktop)
    try:
        frame = fake.grabber.grab(5)
        assert fake.asked == asked and (frame is not None) == bool(how)
        assert not how or fake.grabber.how == how
    finally:
        fake.grabber.close()


def test_an_old_picture_is_not_taken_for_a_new_one(monkeypatch):
    """说画了其实没画，画布上留着的是上一张。"""
    fake = _Desktop(monkeypatch, front=False, window_draws=False)
    try:
        assert fake.grabber._canvas(640, 480)
        fake.grabber._view[:240] = 200
        assert fake.grabber.grab(5) is None and fake.grabber.how == "要来的是空画面"
    finally:
        fake.grabber.close()


def test_the_window_may_belong_to_any_process_of_that_name(monkeypatch):
    windows = {11: (1, 400, 300), 12: (2, 1920, 1080), 13: (3, 2560, 1440)}  # 窗口 -> 进程、大小

    def client(hwnd, rect):
        rect._obj.right, rect._obj.bottom = windows[hwnd][1:]

    def owner(hwnd, pid):
        pid._obj.value = windows[hwnd][0]

    user32 = SimpleNamespace(
        EnumWindows=lambda each, _p: [each(hwnd, None) for hwnd in windows],
        GetWindowThreadProcessId=owner, GetClientRect=client,
        IsWindowVisible=lambda _h: 1, IsIconic=lambda _h: 0)
    monkeypatch.setattr(screen, "_window_api", lambda: (user32, None))
    assert screen.window_of({1, 2}) == 12
    assert screen.window_of({9}) is None and screen.window_of(set()) is None
