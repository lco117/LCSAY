"""托盘菜单与点 × 的三选一。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QPushButton, QSystemTrayIcon

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.main_window import MainWindow
from lcsay.ui.tray import TrayController


@pytest.fixture()
def setup(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    ctx = AppContext(Settings(theme="dark", ui_lang="zh"))
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    calls: list[str] = []
    tray = TrayController(ctx, win, lambda: (calls.append("show"), win.show()),
                          lambda: calls.append("quit"))
    win.show()
    yield ctx, win, tray, calls
    tray.stop()
    win.allow_close()
    win.close()
    set_language(previous)


def _buttons(ctx) -> dict[str, QPushButton]:
    return {b.text(): b for b in ctx.host.findChildren(QPushButton) if b.isVisible()}


def test_close_asks_three_ways(setup):
    ctx, win, _tray, calls = setup
    win.close()
    assert win.isVisible() and ctx.host.active
    assert list(_buttons(ctx)) == ["退出", "后台运行", "取消"]
    _buttons(ctx)["取消"].click()
    assert not ctx.host.active and calls == []
    win.close()
    _buttons(ctx)["退出"].click()
    assert calls == ["quit"]


def test_second_close_does_not_stack(setup):
    ctx, win, _tray, _calls = setup
    win.close()
    first = _buttons(ctx)["取消"]
    win.close()
    assert _buttons(ctx)["取消"] is first


def test_background_hides_when_tray_available(setup, monkeypatch):
    ctx, win, tray, _calls = setup
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    assert tray.start()
    messages: list[str] = []
    ctx.status.connect(messages.append)
    win.close()
    _buttons(ctx)["后台运行"].click()
    assert not win.isVisible()
    assert messages[-1] == "已收进托盘，右键托盘图标可以退出"


def test_background_minimizes_without_tray(setup, monkeypatch):
    ctx, win, tray, _calls = setup
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False))
    assert not tray.start()
    win.close()
    _buttons(ctx)["后台运行"].click()
    assert win.isMinimized()


def test_menu_labels_and_actions(setup, monkeypatch):
    ctx, _win, tray, calls = setup
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    tray.start()
    labels = [a.text() for k, a in tray.actions.items() if k != "toggle"]
    assert labels == ["显示窗口", "打字说话", "边说边粘贴到当前窗口",
                      "扬声器通道", "同声传译", "译译", "退出"]
    events: list[str] = []
    ctx.bridge.engine_event.connect(lambda name, _p: events.append(name))
    for action in tray.actions.values():
        action.trigger()
    assert events == ["toggle", "quick_input", "dictation_toggle", "toggle_speaker", "tts_toggle"]
    assert calls == ["show", "quit"]
    assert ctx.settings.pet_enabled                  # 托盘里点一下就打开桌宠
    tray._on_activated(QSystemTrayIcon.ActivationReason.Trigger)
    assert calls[-1] == "show"
