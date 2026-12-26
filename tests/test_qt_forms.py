"""Qt 表单：控件与 Settings 双向绑定；翻译页本地/云端切换。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QWidget

from lcsay.i18n import current_language, set_language
from lcsay.settings import ENGINE_INDEX, ENGINE_LOCAL, Settings
from lcsay.ui.context import AppContext
from lcsay.ui.forms import Card, FormBuilder, HintRow
from lcsay.ui.pages import PAGES, page_index


@pytest.fixture()
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    yield AppContext(Settings(ui_lang="zh"))
    set_language(previous)


def test_form_writes_back_and_reloads(qtbot, ctx):
    host = QWidget()
    qtbot.addWidget(host)
    card = Card("翻译", parent=host)
    form = FormBuilder(ctx, card.grid, card)
    switch = form.check("show_source", "译文后面带上原文（译文 (原文)）")
    spin = form.spin("timeout_s", "请求超时秒", 2, 60, 1)
    combo = form.combo("separator", "句间分隔",
                       [("nl", "一句一行（nl）"), ("space", "空格隔开（space）")])
    switch.setChecked(not ctx.settings.show_source)
    assert ctx.settings.show_source is switch.isChecked()
    spin.setValue(20)
    assert ctx.settings.timeout_s == 20.0
    combo.setCurrentIndex(1)
    assert ctx.settings.separator == "space"
    assert ctx._save_timer.isActive()           # 改了就排一次防抖保存
    ctx.settings.separator = "nl"
    form.reload()
    assert combo.currentData() == "nl"


def test_translate_local_toggle_swaps_profile(qtbot, ctx):
    from lcsay.ui.pages.translate import TranslatePage

    ctx.settings.apply_engine_preset(ENGINE_INDEX)
    ctx.settings.api_key = "sk-remote"
    page = TranslatePage(ctx, PAGES[page_index("translate")])
    qtbot.addWidget(page)
    page.show()
    switch = page.form.widgets["mt_local_enabled"]
    switch.setChecked(True)
    assert ctx.settings.engine == ENGINE_LOCAL
    assert not page._remote_rows[1].isVisible()
    assert page._local_rows[0].isVisible()
    switch.setChecked(False)
    assert ctx.settings.engine == ENGINE_INDEX
    assert ctx.settings.api_key == "sk-remote"   # 云端那份原样还回来


def test_hotkey_record_and_dirty(qtbot, ctx):
    from PySide6.QtCore import Qt

    from lcsay.ui.pages.about import AboutPage

    page = AboutPage(ctx, PAGES[page_index("about")])
    qtbot.addWidget(page)
    page.show()
    assert not page.apply_btn.isEnabled()            # 没改动：应用按钮灰着
    page._toggle_record("ocr_hotkey")
    entry = page.entries["ocr_hotkey"]
    qtbot.keyClick(entry, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier
                   | Qt.KeyboardModifier.ShiftModifier)
    assert entry.text() == "ctrl+shift+k"
    assert page._recording is None
    assert page.apply_btn.isEnabled()
    assert page.status_labels["ocr_hotkey"].text() == "待应用"
    page._toggle_record("hotkey")                    # 裸字母不收，Esc 取消
    qtbot.keyClick(page.entries["hotkey"], Qt.Key.Key_A)
    assert page._recording == "hotkey"
    qtbot.keyClick(page.entries["hotkey"], Qt.Key.Key_Escape)
    assert page._recording is None


def test_language_change_rebuilds_pages(qtbot, ctx):
    from lcsay.ui.main_window import MainWindow

    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.show_page(page_index("about"))
    about = win.current_page
    about.lang_combo.setCurrentIndex(about.lang_combo.findData("en"))
    assert ctx.settings.ui_lang == "en"
    assert win.current_page is not about                 # 整页重建了
    assert win.stack.currentIndex() == page_index("about")
    assert win.sidebar.buttons[0].text().strip() == "Home"
    win.allow_close()


def test_help_dot_sits_right_after_the_hint_text(qtbot):
    from PySide6.QtWidgets import QWidget

    from lcsay.ui.forms import Card

    host = QWidget()
    qtbot.addWidget(host)
    card = Card("扬声器通道（别人说的话）", "监听设备", host, more="监听设备")
    card.setGeometry(0, 0, 900, 160)
    host.resize(900, 200)
    host.show()
    row = card.findChild(HintRow)
    qtbot.waitUntil(lambda: row.width() > 600)
    text = row.label.fontMetrics().horizontalAdvance(row.label.text())
    assert text <= row.dot.x() <= text + 20                 # 紧跟着字，不在最右边


def test_the_paste_hotkey_can_be_set_next_to_the_switch(qtbot, ctx, monkeypatch):
    """「语音输入法」卡片里录完马上生效；「通用与关于」页的那一行跟着变。"""
    from PySide6.QtCore import Qt

    from lcsay.ui import hotkeys
    from lcsay.ui.pages.about import AboutPage
    from lcsay.ui.pages.output import OutputPage

    asked = []

    def register(self, key, spec):
        asked.append((key, spec))
        self.notes[key] = ("已注册", True)
        return True

    monkeypatch.setattr(hotkeys.HotkeyController, "_register_one", register)
    output = OutputPage(ctx, PAGES[page_index("output")])
    about = AboutPage(ctx, PAGES[page_index("about")])
    for page in (output, about):
        qtbot.addWidget(page)
        page.show()
    field = output.dictation_key
    assert field.entry.text() == "shift+alt+d"
    field.record.click()
    qtbot.keyClick(field.entry, Qt.Key.Key_J, Qt.KeyboardModifier.ControlModifier
                   | Qt.KeyboardModifier.AltModifier)
    assert ctx.settings.dictation_hotkey == field.entry.text() == "ctrl+alt+j"
    assert asked == [("dictation_hotkey", "ctrl+alt+j")]        # 别的热键不重来
    assert about.entries["dictation_hotkey"].text() == "ctrl+alt+j"
    assert not about.apply_btn.isEnabled()

    field.record.click()
    qtbot.keyClick(field.entry, Qt.Key.Key_Escape)              # 取消：不变
    field._change("nonsense")
    assert ctx.settings.dictation_hotkey == "ctrl+alt+j" and len(asked) == 1
    field._change("")                                           # 清空：用默认的
    assert ctx.settings.dictation_hotkey == "shift+alt+d"
