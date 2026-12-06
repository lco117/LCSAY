"""语音识别页的音量阈值：条、开关、拖动都写回设置。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, Qt

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.pages import page_index


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh"))
    ensure_controllers(context)
    yield context
    set_language(previous)


def _page(qtbot, ctx):
    from lcsay.ui.main_window import MainWindow

    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.resize(980, 700)
    win.show_page(page_index("asr"))
    win.show()
    return win, win.current_page


def test_gate_defaults_off_and_toggle_persists(qtbot, ctx):
    _win, page = _page(qtbot, ctx)
    assert ctx.settings.mic_gate_enabled is False
    assert not page.gate_switch.isChecked()
    page.gate_switch.setChecked(True)
    assert ctx.settings.mic_gate_enabled is True
    assert page.meter.gate_on


def test_drag_sets_threshold_in_range(qtbot, ctx):
    _win, page = _page(qtbot, ctx)
    bar = page.meter
    qtbot.mouseClick(bar, Qt.MouseButton.LeftButton, pos=QPoint(bar.width() // 2, 10))
    assert -50 <= ctx.settings.mic_gate_db <= -40            # 条中点 ≈ -45 dB
    assert page.gate_label.text() == f"{ctx.settings.mic_gate_db} dB"
    qtbot.mouseClick(bar, Qt.MouseButton.LeftButton, pos=QPoint(bar.width() + 50, 10))
    assert ctx.settings.mic_gate_db == -20                   # 拖出右边也夹在量程内
    bar.set_level(0.8)
    assert bar.shown > 0
