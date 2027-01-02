"""首次设置向导与启动收尾。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui import startup as startup_module
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.main_window import MainWindow
from lcsay.ui.pages import PAGES
from lcsay.ui.updates import UpdateController


@pytest.fixture()
def setup(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(startup_module, "AFTER_WIZARD_MS", 1)
    monkeypatch.setattr(startup_module, "model_status", lambda *_a: {"present": False})
    previous = current_language()
    set_language("zh")
    ctx = AppContext(Settings(theme="dark", ui_lang="zh"))
    ensure_controllers(ctx)
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    updates = UpdateController(ctx, win, lambda: None)
    startup = startup_module.StartupController(ctx, win, updates)
    messages: list[str] = []
    ctx.status.connect(messages.append)
    win.resize(1200, 820)
    win.show()
    qtbot.waitExposed(win)
    yield ctx, win, startup, messages
    if startup.wizard is not None:              # 没走完的向导：定时器不停会去摸已删掉的窗口
        startup.wizard.close(skipped=True)
    startup.close()
    updates.close()
    ctx.hotkeys.stop_all()
    win.allow_close()
    win.close()
    set_language(previous)


def _button(widget, text: str) -> QPushButton:
    return next(b for b in widget.findChildren(QPushButton)
                if b.text() == text and not b.isHidden())


def test_steps_visit_their_pages_and_ring_targets(setup, qtbot):
    ctx, win, startup, _messages = setup
    startup.start_wizard()
    wizard = startup.wizard
    assert wizard is not None and len(wizard.steps) == 4
    places = set()
    for index, step in enumerate(wizard.steps):
        assert wizard.index == index
        assert PAGES[win.stack.currentIndex()].key == step.page
        qtbot.waitUntil(lambda: wizard.ring_box() is not None, timeout=2000)
        qtbot.wait(80)
        card = wizard.card.geometry()
        assert win.body_area.rect().contains(card), (step.title, card)
        # 第 ② 步带三张截图，卡片很高；其余步骤卡片位置不变，也不压住红框
        if not step.images:
            places.add((card.x(), card.width(), card.y() + card.height()))
            assert not card.intersects(wizard.ring_box()), (step.title, card, wizard.ring_box())
        wizard.next_button.click()
    assert len(places) == 1, places                      # 卡片从头到尾钉在同一个底边上
    assert startup.wizard is None and ctx.settings.wizard_done
    assert PAGES[win.stack.currentIndex()].key == "home"     # 收尾落在首页


def test_skip_then_asks_for_model(setup, qtbot):
    ctx, _win, startup, messages = setup
    startup.start_wizard()
    startup.wizard.skip_button.click()
    assert messages[-1] == "向导已跳过（「通用与关于」页可以重看）"
    qtbot.waitUntil(lambda: ctx.host.active, timeout=2000)
    _button(ctx.host.card, "稍后").click()
    assert not ctx.host.active


def test_download_now_goes_to_asr_page(setup, qtbot, monkeypatch):
    ctx, win, startup, _messages = setup
    started: list[object] = []
    monkeypatch.setattr(ctx.models, "start_download", started.append)
    startup.first_run_check()
    _button(ctx.host.card, "现在下载").click()
    assert PAGES[win.stack.currentIndex()].key == "asr" and len(started) == 1


def test_gpu_library_only_is_refilled_without_asking(setup, monkeypatch):
    """模型在、只缺显卡加速库：不弹框问「稍后 / 现在下载」，后台静默补下。"""
    ctx, _win, startup, _messages = setup
    monkeypatch.setattr(startup_module, "model_status", lambda *_a: {"present": True})
    monkeypatch.setattr(startup_module.gpulib, "needed", lambda _b: True)
    calls: list = []
    monkeypatch.setattr(ctx.models, "refill_gpu", lambda: calls.append(1) or True)
    startup.first_run_check()
    assert calls == [1]
    assert not ctx.host.active


def test_escape_closes_dialog_before_wizard(setup, qtbot):
    ctx, _win, startup, _messages = setup
    startup.start_wizard()
    ctx.host.choice("标题", "", [("好", True, "primary")])
    startup.wizard._on_escape()
    assert not ctx.host.active and startup.wizard is not None
    startup.wizard._on_escape()
    assert startup.wizard is None


def test_language_change_rerenders_card(setup, qtbot):
    _ctx, win, startup, _messages = setup
    startup.start_wizard()
    about = win.pages[win.stack.currentIndex()]
    about.lang_combo.setCurrentIndex(about.lang_combo.findData("en"))
    qtbot.waitUntil(
        lambda: any(lbl.text() == "First-time setup" or "Step" in lbl.text()
                    for lbl in startup.wizard.card.findChildren(QLabel)), timeout=2000)
    qtbot.waitUntil(lambda: startup.wizard.ring_box() is not None, timeout=2000)


def test_hotkey_recording_keeps_escape(setup, qtbot):
    _ctx, win, startup, _messages = setup
    startup.start_wizard()
    startup.wizard.index = 0
    startup.wizard.render()
    about = win.pages[win.stack.currentIndex()]
    about.record_buttons["hotkey"].click()
    qtbot.keyClick(about.entries["hotkey"], Qt.Key.Key_Escape)
    assert startup.wizard is not None


def test_secret_warning_only_once(setup, qtbot):
    ctx, _win, _startup, _messages = setup
    ctx.bridge.post("secret_error", {"why": "x"})
    assert ctx.host.active
    _button(ctx.host.card, "知道了").click()
    ctx.bridge.post("secret_error", {"why": "x"})
    assert not ctx.host.active


def test_need_model_asks_once(setup, qtbot):
    ctx, _win, _startup, _messages = setup
    ctx.bridge.post("need_model", {})
    ctx.bridge.post("need_model", {})
    assert ctx.host.active and not ctx.host._queue
    _button(ctx.host.card, "稍后").click()
    assert not ctx.host.active


def test_start_checks_open_wizard_only_first_time(setup, qtbot):
    ctx, _win, startup, _messages = setup
    startup.after_start_checks()
    assert startup.wizard is not None
    startup.wizard.close(skipped=False)
    qtbot.waitUntil(lambda: ctx.host.active, timeout=2000)
    ctx.host.close_card()
    startup._asking_model = False
    startup.after_start_checks()
    assert startup.wizard is None and ctx.host.active


def test_ring_stays_under_the_card_and_both_stay_on_top(setup, qtbot):
    """只在顺序乱了时才置顶：每 60 ms 无条件 raise 会让整个窗口一直重画。"""
    _ctx, win, startup, _messages = setup
    startup.start_wizard()
    wizard = startup.wizard
    qtbot.waitUntil(lambda: wizard.ring is not None and not wizard.ring.isHidden(), timeout=2000)

    def stacked():
        return [c for c in win.body_area.children()
                if isinstance(c, QWidget) and not c.isHidden()]

    assert stacked()[-2:] == [wizard.ring, wizard.card]
    intruder = QWidget(win.body_area)
    intruder.show()
    qtbot.waitUntil(lambda: stacked()[-2:] == [wizard.ring, wizard.card], timeout=2000)


def test_language_buttons_switch_the_interface_and_default_pairs(setup, qtbot):
    ctx, _win, startup, _messages = setup
    startup.start_wizard()
    startup.wizard.card.findChild(QPushButton, "Lang_ja").click()
    qtbot.waitUntil(lambda: ctx.settings.ui_lang == "ja", timeout=2000)
    assert ctx.settings.source_lang == "ja" and ctx.settings.speaker_target_lang == "ja"
    qtbot.waitUntil(lambda: startup.wizard.card.findChild(QPushButton, "Lang_ja").isChecked(),
                    timeout=2000)


def test_keeping_the_suggested_language_still_sets_the_pairs(setup, qtbot):
    ctx, _win, startup, _messages = setup
    ctx.settings.ui_lang, ctx.settings.speaker_target_lang = "ko", "en"
    startup.start_wizard()
    startup.wizard.skip_button.click()
    assert ctx.settings.langs_init and ctx.settings.speaker_target_lang == "ko"
