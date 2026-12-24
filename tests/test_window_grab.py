"""反复抓同一扇窗口：画布留着用，换了大小才重建。"""

from __future__ import annotations

import sys

import pytest

if sys.platform != "win32":
    pytest.skip("只在 Windows 上抓窗口", allow_module_level=True)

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


def test_a_window_that_stopped_responding_is_not_asked_to_draw():
    from types import SimpleNamespace

    def client(_hwnd, rect):
        rect._obj.right, rect._obj.bottom = 640, 480
        return 1

    asked: list[int] = []
    grabber = WindowGrabber()
    grabber._user32 = SimpleNamespace(GetClientRect=client, IsHungAppWindow=lambda _h: 1,
                                      PrintWindow=lambda *_a: asked.append(1))
    assert grabber.grab(5) is None and not asked
    grabber.close()
