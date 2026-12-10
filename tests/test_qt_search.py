"""能打字筛选的下拉：语言按各种叫法都搜得到。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt

from lcsay.ui.forms import lang_options
from lcsay.ui.widgets.search_popup import SearchCombo


@pytest.fixture()
def combo(qtbot):
    box = SearchCombo()
    for value, label in lang_options(True):
        box.addItem(label, value)
    qtbot.addWidget(box)
    box.show()
    return box


@pytest.mark.parametrize(("typed", "code"), [
    ("ja", "ja"), ("日语", "ja"), ("japanese", "ja"), ("日本", "ja"), ("français", "fr"),
    ("自动", "auto")])
def test_every_name_of_a_language_finds_it(combo, qtbot, typed, code):
    combo.showPopup()
    combo.popup.edit.setText(typed)
    qtbot.keyClick(combo.popup.edit, Qt.Key.Key_Return)
    assert combo.currentData() == code and combo.popup is None


def test_no_match_keeps_the_choice(combo, qtbot):
    combo.setCurrentIndex(2)
    combo.showPopup()
    combo.popup.edit.setText("没有这种语言")
    assert combo.popup.visible_labels() == []
    qtbot.keyClick(combo.popup.edit, Qt.Key.Key_Return)
    assert combo.currentIndex() == 2
    combo.hidePopup()
