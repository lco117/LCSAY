"""热词胶囊：增删不能动到用户原有的内容。"""

from __future__ import annotations

from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.pages import PAGES, page_index


def test_chips_add_and_remove_keep_existing_words(qtbot, tmp_path, monkeypatch):
    from lcsay.ui.pages.hotwords import HotwordsPage

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    long = "很长的一句话" * 8
    old = f"小绫, 绫波\nVR Chat\n{long}"
    ctx = AppContext(Settings(hotword_enabled=True, hotwords=old))
    page = HotwordsPage(ctx, PAGES[page_index("hotwords")])
    qtbot.addWidget(page)
    assert page.chips.terms() == ["小绫", "绫波", "VR Chat", long]
    assert ctx.settings.hotwords == old                     # 只是打开看看，一个字不改

    page.input.setText("桐谷和人，小绫")
    page.input.returnPressed.emit()
    assert ctx.settings.hotwords.split("\n") == ["小绫", "绫波", "VR Chat", long, "桐谷和人"]
    assert page.input.text() == ""

    page.remove("绫波")
    assert page.chips.terms() == ["小绫", "VR Chat", long, "桐谷和人"]

    page.clear_btn.click()
    assert page.chips.terms()                               # 点一下只是确认
    page.clear_btn.click()
    assert ctx.settings.hotwords == "" and page.chips.terms() == []
