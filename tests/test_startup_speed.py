"""启动提速的几处机关：原生启动画面、后台填字体库、主窗口第一帧。"""

from __future__ import annotations

import os

import pytest

from lcsay import winsplash
from lcsay.__main__ import GUI_FLAGS


def test_gui_flags_cover_smoke_and_verbose():
    assert set() <= GUI_FLAGS
    assert {"-v", "--smoke-ui"} <= GUI_FLAGS
    assert not {"--version"} <= GUI_FLAGS        # 命令行用法不挂启动画面


def test_native_splash_skipped_offscreen(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(winsplash, "_current", None)
    assert winsplash.show() is False
    assert winsplash.shown_ms() is None
    winsplash.close()                               # 没挂上时收起也不出错


@pytest.mark.skipif(os.name != "nt", reason="问的是 Windows 的 GDI")
def test_installed_fonts_asks_gdi():
    from lcsay.ui.fontwarm import installed

    found = installed(["Segoe UI", "No Such Font Family 123", ""])
    assert found == {"Segoe UI"}


def test_fade_in_ends_opaque_then_calls_back(qtbot):
    pytest.importorskip("PySide6")
    from types import SimpleNamespace

    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication, QWidget

    from lcsay.ui.app import LcsayQtApp

    widget = QWidget()
    qtbot.addWidget(widget)
    widget.setWindowOpacity(0.0)
    widget.show()
    seen: list[float] = []
    LcsayQtApp._fade_in(SimpleNamespace(window=widget),            # type: ignore[arg-type]
                        lambda: seen.append(widget.windowOpacity()))
    qtbot.waitUntil(lambda: bool(seen), timeout=3000)
    assert seen == [1.0]
    # 动画是 widget 的子对象，而 widget 只靠动画回调里的闭包撑着：要趁这里还拿着它，把动画
    # 删掉。留到函数返回后再删，释放闭包会连父窗口一起析构，删到一半的动画被再删一次（崩进程）
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)


def test_first_frame_fires_once_after_paint(qtbot):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QWidget

    from lcsay.ui.app import FirstFrame

    calls: list[int] = []
    widget = QWidget()
    qtbot.addWidget(widget)
    FirstFrame(widget, lambda: calls.append(1))
    widget.resize(120, 80)
    widget.show()
    qtbot.waitUntil(lambda: calls == [1], timeout=3000)
    widget.update()
    widget.repaint()
    qtbot.wait(50)
    assert calls == [1]
