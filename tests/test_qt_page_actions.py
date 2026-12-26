"""把主窗口里每一页的每个控件都操作一遍：槽函数里抛异常，pytest-qt 就判失败。

按钮背后有删文件、开网页、联网下载这些动作，所以先在沙箱里把出口全部堵上。
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSlider,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QSpinBox,
    QWidget,
)

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.pages import PAGES


class OutputStream:
    def __init__(self, **_kw):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass

    def abort(self):
        pass

    def write(self, _data):
        pass


def fake_sounddevice():
    devices = [
        {"name": "Mic", "max_input_channels": 1, "max_output_channels": 0, "hostapi": 0,
         "default_samplerate": 48000.0},
        {"name": "Out", "max_input_channels": 0, "max_output_channels": 2, "hostapi": 0,
         "default_samplerate": 48000.0},
    ]
    return SimpleNamespace(
        query_devices=lambda device=None, kind=None: devices if device is None else devices[0],
        query_hostapis=lambda _i=None: {"name": "MME", "default_output_device": 1},
        check_input_settings=lambda **_kw: None, check_output_settings=lambda **_kw: None,
        InputStream=OutputStream, OutputStream=OutputStream, RawOutputStream=OutputStream,
        default=SimpleNamespace(device=(0, 1)), PortAudioError=OSError,
        rec=lambda frames, **_kw: np.zeros((frames, 1), np.float32), wait=lambda: None,
        play=lambda *_a, **_kw: None, stop=lambda: None, sleep=lambda _ms: None)


@pytest.fixture
def sandbox(monkeypatch, tmp_path):
    """没有网络、没有声卡、开不了别的程序、删不了临时目录之外的东西。"""
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    temp = Path(tempfile.gettempdir()).resolve()

    def refuse(*_a, **_k):
        raise OSError("sandbox: no network / processes")

    def inside(function):
        def guarded(path, *a, **k):
            if not Path(os.fsdecode(path)).resolve().is_relative_to(temp):
                raise AssertionError(f"sandbox: refusing to delete {path}")
            return function(path, *a, **k)

        return guarded

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(os, "startfile", lambda *_a: None, raising=False)
    from PySide6.QtWidgets import QMessageBox

    # 模态确认框在无头环境里会卡住甚至崩：一律当作用户点了「否 / 取消」
    for name in ("warning", "question", "information", "critical"):
        monkeypatch.setattr(QMessageBox, name,
                            staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.No))
    monkeypatch.setattr(QMessageBox, "exec", lambda *_a: 0)
    monkeypatch.setattr("webbrowser.open", lambda *_a, **_k: True)
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda *_a: True)
    monkeypatch.setattr(shutil, "rmtree", inside(shutil.rmtree))
    monkeypatch.setattr(os, "remove", inside(os.remove))
    monkeypatch.setattr(os, "unlink", inside(os.unlink))
    for name in ("getOpenFileName", "getSaveFileName"):
        monkeypatch.setattr(QFileDialog, name, lambda *_a, **_k: ("", ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_a, **_k: ([], ""))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_a, **_k: "")
    monkeypatch.setattr(QDialog, "exec", lambda _self: 0)
    monkeypatch.setattr(QMenu, "exec", lambda _self, *_a: None)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sounddevice())
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", None)
    monkeypatch.setitem(sys.modules, "openvr", None)
    previous = current_language()
    set_language("zh")
    yield tmp_path
    set_language(previous)


def settle(qtbot, seconds=0.05):
    end = time.time() + seconds
    while time.time() < end:
        QApplication.processEvents()
        time.sleep(0.005)


def operate(widget: QWidget) -> None:
    if isinstance(widget, QComboBox):
        for index in [*range(min(widget.count(), 6)), 0]:
            widget.setCurrentIndex(index)
            widget.activated.emit(index)
    elif isinstance(widget, QAbstractButton):
        widget.click()
        if widget.isCheckable():
            widget.click()
    elif isinstance(widget, QSpinBox):
        for value in (widget.maximum(), widget.minimum()):
            widget.setValue(value)
    elif isinstance(widget, QAbstractSlider):
        for value in (widget.maximum(), widget.minimum()):
            widget.setValue(value)
            widget.sliderReleased.emit()
    elif isinstance(widget, QLineEdit):
        widget.setText("abc")
        widget.editingFinished.emit()
        widget.returnPressed.emit()
    elif isinstance(widget, QPlainTextEdit):
        widget.setPlainText("一行\nabc => d")


KINDS = (QComboBox, QAbstractButton, QSpinBox, QAbstractSlider, QLineEdit, QPlainTextEdit)


def exercise(root: QWidget) -> int:
    """点遍 root 里的控件；中途被重建掉的跳过。"""
    from shiboken6 import isValid

    done = 0
    for widget in root.findChildren(QWidget):
        if not isValid(widget) or not isinstance(widget, KINDS):
            continue
        if widget.isEnabled() and not widget.objectName().startswith(("win_", "title_")):
            operate(widget)
            QApplication.processEvents()
            done += 1
    return done


@pytest.fixture
def window(qtbot, sandbox):
    from lcsay.ui.main_window import MainWindow

    ctx = AppContext(Settings(ui_lang="zh"))
    main = MainWindow(ctx)
    qtbot.addWidget(main)
    main.resize(1100, 800)
    main.show()
    yield main
    main.allow_close()
    main.close()
    ctx._save_timer.stop()


@pytest.mark.parametrize("key", [spec.key for spec in PAGES])
def test_every_control_on_the_page(qtbot, window, key):
    window.show_page_key(key)
    settle(qtbot)
    assert exercise(window.current_page) > 0
    settle(qtbot, 0.2)


@pytest.mark.parametrize("key", [spec.key for spec in PAGES])
def test_page_with_a_real_engine(qtbot, window, key):
    """挂上真引擎（没网、没模型、没声卡），走到“有引擎”那一侧的分支。"""
    from lcsay.engine import Engine

    engine = Engine(lambda: window.ctx.settings, on_event=window.ctx.bridge.post)
    window.ctx.engine = engine
    try:
        window.show_page_key(key)
        settle(qtbot)
        exercise(window.current_page)
        settle(qtbot, 0.2)
        window.ctx.settings_changed.emit("target_lang")
        window.ctx.scene_applied.emit()
        window.rebuild_pages()
        settle(qtbot)
    finally:
        window.ctx.engine = None
        engine.close()


def test_theme_and_navigation(qtbot, window):
    for spec in PAGES:
        window.show_page_key(spec.key)
    for theme in ("light", "dark"):
        window.ctx.settings.theme = theme
        window.ctx.tokens = __import__("lcsay.ui.theme", fromlist=["tokens_for"]).tokens_for(theme)
        window.ctx.theme_changed.emit(window.ctx.tokens)
    window.set_status("x")
    window.ctx.flash("提示")
    qtbot.mouseClick(window, Qt.MouseButton.LeftButton)
    settle(qtbot)


def test_output_page_shows_rows_only_when_their_switch_is_on(qtbot, tmp_path, monkeypatch):
    from lcsay.settings import Settings
    from lcsay.ui.context import AppContext
    from lcsay.ui.pages import PAGES, page_index
    from lcsay.ui.pages.output import OutputPage

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ctx = AppContext(Settings(ui_lang="zh"))
    page = OutputPage(ctx, PAGES[page_index("output")])
    qtbot.addWidget(page)
    widgets = {key: w for form in page.forms for key, w in form.widgets.items()}
    assert all(w.isHidden() for w in page.autohide_rows) and page.autohide_rows
    widgets["overlay_autohide"].setChecked(True)
    assert ctx.settings.overlay_autohide and not any(w.isHidden() for w in page.autohide_rows)
    assert widgets["clipboard_auto_paste"].isEnabled()
    assert not widgets["dictation_autostop"].isEnabled()        # 没当输入法用：没什么可停的
    widgets["dictation_paste"].setChecked(True)
    assert ctx.settings.dictation_paste and not widgets["clipboard_auto_paste"].isEnabled()
    assert widgets["dictation_autostop"].isEnabled()
    assert all(w.isHidden() for w in page.autostop_rows) and page.autostop_rows
    widgets["dictation_autostop"].setChecked(True)
    assert ctx.settings.dictation_autostop and not any(w.isHidden() for w in page.autostop_rows)
    picker = page.stop_picker
    assert picker.own.isHidden()
    picker.segments.buttons["custom"].click()
    picker.box.setValue(75)
    assert ctx.settings.dictation_autostop_s == 75 and not picker.own.isHidden()
    picker.segments.buttons["15"].click()
    assert ctx.settings.dictation_autostop_s == 15 and picker.own.isHidden()
