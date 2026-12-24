"""请系统抓窗口：只要现在的画面，窗口大小变了自己重开。"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

if sys.platform != "win32":
    pytest.skip("只在 Windows 上抓窗口", allow_module_level=True)

from lcsay import window_capture
from lcsay.window_capture import WindowStream, _crop, borderless

RESIZED = "大小变了"


def _edges(box):
    return box and (box.left, box.top, box.right, box.bottom)


def test_the_title_bar_and_borders_are_cut_off():
    assert _edges(_crop((8, 31), (960, 540), (976, 579))) == (8, 31, 968, 571)
    assert _edges(_crop((0, 0), (2560, 1440), (2560, 1440))) == (0, 0, 2560, 1440)   # 全屏
    assert _edges(_crop((-8, 0), (3000, 100), (2560, 1440))) == (0, 0, 2560, 100)    # 正在改大小
    assert _crop((0, 0), (4, 4), (100, 100)) is None


class _Stream(WindowStream):
    """不碰系统：每开一次，依次给出 `opens` 里的一串画面；None 是这一刻还没有。"""

    def __init__(self, *opens):
        super().__init__()
        self.opens = iter(opens)
        self.queue: list = []
        self.log: list[str] = []

    def _start(self, hwnd):
        self.log.append("开")
        self._session, self._hwnd, self.queue = object(), hwnd, list(next(self.opens))

    def _stop(self):
        if self._session:
            self.log.append("关")
        self._session = None

    def _next(self):
        return self.queue.pop(0) if self.queue else None

    def _read(self, frame, _hwnd):
        self.log.append(frame)
        return frame != RESIZED


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    for name in ("FIRST_S", "NEXT_S", "POLL_S"):
        monkeypatch.setattr(window_capture, name, 0.0)
    monkeypatch.setattr(window_capture, "_release", lambda _obj: None)


def test_pictures_left_over_from_last_time_are_dropped():
    stream = _Stream([None, "1", "旧", "旧", "2"])
    assert stream.grab(7) is not None and stream.grab(7) is not None
    assert stream.log == ["开", "1", "2"]


@pytest.mark.parametrize("second", [[], [None, RESIZED]])          # 一直没有新的 / 改了大小
def test_it_starts_over_when_there_is_nothing_usable(second):
    stream = _Stream([None, "1", *second], [None, "2"])
    assert stream.grab(7) is not None and stream.grab(7) is not None
    assert [one for one in stream.log if one != RESIZED] == ["开", "1", "关", "开", "2"]


def test_it_gives_up_for_now_when_a_fresh_start_brings_nothing():
    stream = _Stream([], [None, "1"])
    assert stream.grab(7) is None and stream.log == ["开", "关"]
    assert stream.grab(7) is not None                               # 下次再来


def test_another_window_means_starting_over():
    stream = _Stream([None, "1"], [None, "2"])
    assert stream.grab(7) is not None and stream.grab(8) is not None
    assert stream.log == ["开", "1", "关", "开", "2"]


def test_the_yellow_frame_stays_when_windows_says_no(monkeypatch):
    borderless.cache_clear()
    assert borderless() in (True, False)                            # 真的去问一次：不出错、不卡住
    monkeypatch.setattr(sys, "getwindowsversion", lambda: SimpleNamespace(build=26100))

    def refuse():
        raise OSError("没有这个接口")

    for ask, allowed in ((lambda: True, True), (lambda: False, False), (refuse, False)):
        borderless.cache_clear()
        monkeypatch.setattr(window_capture, "_ask_borderless", ask)
        assert borderless() is allowed
    borderless.cache_clear()
    monkeypatch.setattr(sys, "getwindowsversion", lambda: SimpleNamespace(build=19045))
    monkeypatch.setattr(window_capture, "_ask_borderless", lambda: True)
    assert not borderless()                                         # Windows 10 去不掉
    borderless.cache_clear()


def test_a_window_that_does_not_exist_is_an_error_not_a_crash(monkeypatch):
    monkeypatch.undo()                                              # 这一条真的去问系统
    stream = WindowStream()
    with pytest.raises(OSError):
        stream.grab(0)
    stream.close()
    stream.close()
