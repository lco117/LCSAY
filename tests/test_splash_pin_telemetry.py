"""启动画面的绘制线程（不真开窗口）、钉住字幕窗的交互、使用统计的边角。"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from lcsay import telemetry, winsplash
from lcsay.settings import Settings

windows_only = pytest.mark.skipif(os.name != "nt", reason="Win32 / GDI+")


# ---------------------------------------------------------------- 启动画面
@pytest.fixture
def offscreen_win32(monkeypatch):
    """GDI+ 用真的，建窗口、显示、贴图换成记账。"""
    state = SimpleNamespace(log=[], frames=0, hwnd=1234, monitor=True, messages=[])
    real = winsplash._Win32

    def make():
        api = real()

        def create(*_a):
            state.log.append("create")
            return state.hwnd

        def update(*_a):
            state.frames += 1
            return 1

        def peek(ref, _hwnd, low, _high, _flags):
            if low == winsplash._WM_USER or not state.messages:
                return 0
            if state.frames < state.messages[0][0]:
                return 0
            ref._obj.message = state.messages.pop(0)[1]
            return 1

        api.CreateWindowExW = create
        api.ShowWindow = lambda *_a: state.log.append("show")
        api.DestroyWindow = lambda *_a: state.log.append("destroy")
        api.UpdateLayeredWindow = update
        api.PeekMessageW = peek
        api.TranslateMessage = lambda *_a: 0
        api.DispatchMessageW = lambda *_a: 0
        api.MsgWaitForMultipleObjects = lambda *_a: time.sleep(0.002)
        if not state.monitor:
            api.MonitorFromPoint = lambda *_a: 0
        return api

    monkeypatch.setattr(winsplash, "_Win32", make)
    return state


@windows_only
def test_splash_draws_every_phase_and_fades_out(offscreen_win32):
    state = offscreen_win32
    splash = winsplash.NativeSplash()
    splash._post_thread = lambda *_a: state.messages.append((0, winsplash._WM_FADE))
    # 先放一条无关消息，走分发那条路
    state.messages.append((0, 0x0400 + 7))
    thread = threading.Thread(target=splash._run)
    thread.start()
    assert splash.wait_shown(5) is not None
    deadline = time.time() + 15
    while splash.frames < 1 or time.time() < deadline - 12:
        time.sleep(0.02)
    splash.close()
    thread.join(10)
    assert not thread.is_alive()
    assert state.log == ["create", "show", "destroy"] and state.frames > 5


@windows_only
def test_splash_quit_message_and_every_part(offscreen_win32, monkeypatch):
    state = offscreen_win32
    monkeypatch.setattr(winsplash, "MAX_STEP_MS", 400)          # 几帧就走完整个动画
    state.messages.append((12, winsplash._WM_QUIT))

    def slow(*_a):
        time.sleep(0.12)                                        # 超过卡顿阈值

    splash = winsplash.NativeSplash()
    original = winsplash._Win32

    def make():
        api = original()
        api.MsgWaitForMultipleObjects = slow
        return api

    monkeypatch.setattr(winsplash, "_Win32", make)
    splash._run()
    assert splash.frames >= 5 and splash.stalls and splash.worst_gap_ms > 0


@windows_only
@pytest.mark.parametrize("case", ["closed_early", "no_monitor", "no_window"])
def test_splash_gives_up_quietly(offscreen_win32, case):
    state = offscreen_win32
    splash = winsplash.NativeSplash()
    if case == "closed_early":
        splash.close()
    state.monitor = case != "no_monitor"
    if case == "no_window":
        state.hwnd = 0
    splash._run()
    assert splash.shown_ms is None and "show" not in state.log


def test_splash_module_functions(monkeypatch):
    assert winsplash.show() is False                            # 离屏
    assert winsplash.wait_shown() is None and winsplash.stats() is None
    assert winsplash.shown_ms() is None


@windows_only
def test_splash_show_and_timeout(monkeypatch):
    calls: list = []

    class Splash:
        started_ms = 1.0
        shown_ms = None
        frames, worst_gap_ms, stalls = 0, 0.0, []

        def start(self):
            calls.append("start")

        def wait_shown(self, _t):
            return None

        def close(self, fade=True):
            calls.append(("close", fade))

    monkeypatch.setenv("QT_QPA_PLATFORM", "windows")
    monkeypatch.setattr(winsplash, "NativeSplash", Splash)
    monkeypatch.setattr(winsplash, "_current", None)
    interval = sys.getswitchinterval()
    try:
        assert winsplash.show() and winsplash.show()
        assert winsplash.stats()[0] == 0
        assert winsplash.wait_shown(0.01) is None
        assert calls == ["start", ("close", False)]
        monkeypatch.setattr(winsplash, "_current", None)

        def broken():
            raise OSError

        monkeypatch.setattr(winsplash, "NativeSplash", broken)
        assert winsplash.show() is False
    finally:
        sys.setswitchinterval(interval)


# ---------------------------------------------------------------- 钉住字幕窗
@pytest.fixture
def pin(qtbot):
    from lcsay.ui.pin_window import PinWindow
    from lcsay.ui.theme import tokens_for

    seen: list = []
    window = PinWindow(tokens_for("dark"), on_move=lambda *a: seen.append(("move", a)),
                       on_close=lambda: seen.append(("close",)),
                       on_style_change=lambda s: seen.append(("style", s)),
                       on_mine=lambda on: seen.append(("mine", on)))
    qtbot.addWidget(window)
    window.seen = seen
    window.show()
    return window


def test_pin_content_and_painting(qtbot, pin):
    pin.set_status("识别中")
    pin.grab()
    pin.set_status("已暂停")
    pin.set_status("加载中")
    pin.append("hello", {"line": 1})
    pin.add_source("原文", 2)
    pin.set_translation("译文", {"line": 2})
    pin.set_speaker("原文", "A", "#ff0000", 2)
    pin.add_mine("我说", "mine", "romaji")
    pin.update_caption("稳", "猜")
    pin.draft_translation("草稿")
    uid = pin.finish_caption("定稿", 3)
    pin.update_caption("又", "来")
    pin.drop_caption(uid)
    pin.append_error("坏了")
    pin.append_note("提示")
    for i in range(30):
        pin.append(f"第 {i} 行很长很长很长很长很长很长很长很长很长很长很长很长", {"line": 10 + i})
    pin.grab()
    qtbot.wait(20)
    assert pin.rows and pin.lines and pin.copy_text()
    assert pin.copy_all()
    pin.clear()
    assert not pin.rows and not pin.copy_all()


def test_pin_drag_edges_and_buttons(qtbot, pin):
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    def event(kind, x, y):
        return QMouseEvent(kind, QPointF(x, y), pin.mapToGlobal(QPointF(x, y)),
                           Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier)

    w, h = pin.width(), pin.height()
    for x, y in ((1, 1), (w - 2, h - 2), (1, h - 2), (w - 2, 1), (w // 2, 1), (1, h // 2),
                 (w // 2, h // 2)):
        pin.mousePressEvent(event(QEvent.Type.MouseButtonPress, x, y))
        pin.mouseMoveEvent(event(QEvent.Type.MouseMove, x + 30, y + 30))
        pin.mouseReleaseEvent(event(QEvent.Type.MouseButtonRelease, x + 30, y + 30))
        pin.mouseMoveEvent(event(QEvent.Type.MouseMove, x, y))
    pin._drag_to(QPoint(0, 0))
    viewport = pin.list.viewport()
    for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove,
                 QEvent.Type.MouseButtonRelease):
        pin.eventFilter(viewport, event(kind, 20, 20))
    pin.eventFilter(viewport, QEvent(QEvent.Type.Leave))
    pin._hover_check()
    pin._report_move()
    pin._report_style()
    if "mic" in pin.buttons:
        pin.buttons["mic"].click()
        pin.buttons["mic"].click()
    pin.set_show_mine(True)
    pin.buttons["gear"].click()
    pin.buttons["gear"].click()
    pin.open_style_menu()
    pin.buttons["copy"].click()
    pin.configure_style()
    pin.apply_style(pin.pin_style)
    pin.buttons["close"].click()
    assert ("close",) in pin.seen and any(s[0] == "mine" for s in pin.seen)


def test_pin_stateless_grows_to_fit(qtbot):
    from lcsay.ui.pin_window import PinWindow
    from lcsay.ui.theme import tokens_for

    window = PinWindow(tokens_for("light"), stateless=True, placeholder="x")
    qtbot.addWidget(window)
    window.show()
    before = window.height()
    for i in range(12):
        window.append(f"行 {i}")
    assert window.height() >= before
    assert window.default_geometry()[0] > 0


# ---------------------------------------------------------------- 使用统计
def test_system_facts_never_raise(monkeypatch):
    assert isinstance(telemetry.gpu_name(), str) and telemetry.ram_gb() >= 0
    assert telemetry.time_zone()
    assert telemetry.system_info()["os"]
    monkeypatch.setattr(telemetry, "os", SimpleNamespace(name="posix", cpu_count=lambda: None,
                                                         environ={}))
    assert telemetry.gpu_name() == "" and telemetry.ram_gb() == 0
    assert telemetry.time_zone().startswith(("UTC", "")) and "cpuCores" not in (
        telemetry.system_info())


@windows_only
def test_system_facts_survive_api_failures(monkeypatch):
    class Broken:
        def __getattr__(self, _name):
            raise OSError

    monkeypatch.setattr(ctypes, "windll", Broken())
    monkeypatch.setattr(ctypes, "cdll", Broken())
    assert telemetry.gpu_name() == "" and telemetry.ram_gb() == 0
    assert telemetry.time_zone().startswith("UTC")


@pytest.fixture
def stats(tmp_path, monkeypatch):
    monkeypatch.setenv(telemetry.URL_ENV, "http://127.0.0.1:1/")
    settings = Settings(usage_stats=True)
    posted: list = []

    def post(url, body, _timeout):
        posted.append(url)
        return 200

    unit = telemetry.Telemetry(lambda: settings, lambda: SimpleNamespace(by_channel={"mic": 1}),
                               directory=tmp_path, post=post)
    unit.cfg, unit.posted = settings, posted
    return unit


def test_unreadable_state_is_never_overwritten(stats, tmp_path):
    (tmp_path / telemetry.STATE_FILE).mkdir()                   # 读它会 OSError
    stats.event("x")
    assert not stats.send()
    assert (tmp_path / telemetry.STATE_FILE).is_dir()


def test_save_failure_and_bad_status(stats, monkeypatch):
    stats.event("x")
    monkeypatch.setattr(telemetry.os, "replace", lambda *_a: (_ for _ in ()).throw(OSError()))
    stats.event("y")
    monkeypatch.undo()
    monkeypatch.setenv(telemetry.URL_ENV, "http://127.0.0.1:1")
    stats._post = lambda *_a: 500
    assert not stats.send()
    stats._post = lambda *_a: (_ for _ in ()).throw(OSError())
    assert not stats.send()


def test_background_loop_samples_and_sends(stats, monkeypatch):
    monkeypatch.setattr(telemetry, "TICK_S", 0.0)
    monkeypatch.setattr(telemetry, "FIRST_SEND_S", 0.0)
    waits = iter([False, False, True])
    stats._stop = SimpleNamespace(wait=lambda _t: next(waits), set=lambda: None)
    stats._run()
    assert stats.posted
    waits = iter([False, True])
    monkeypatch.setattr(stats, "sample", lambda **_k: (_ for _ in ()).throw(RuntimeError()))
    stats._run()


def test_start_stop_and_hooks(stats, monkeypatch):
    stats.start()
    stats.start()
    stats.stop()
    stats.stop()
    assert stats.posted
    seen: list = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: seen.append("main"))
    monkeypatch.setattr(threading, "excepthook", lambda a: seen.append("thread"))
    stats.install_hooks()
    error = ValueError("x")
    sys.excepthook(ValueError, error, None)
    threading.excepthook(SimpleNamespace(exc_value=error, exc_traceback=None))
    assert seen == ["main", "thread"]
    assert any(e["type"] == "crash" for e in stats._load()["queue"])
    monkeypatch.setattr(stats, "event", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError()))
    stats.crash("x", error)
