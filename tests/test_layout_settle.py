"""展开 / 收起设置行时，错误的中间排版不能画出来（看着是整页抖一下）。"""

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from lcsay.ui.context import AppContext
from lcsay.ui.forms import Card
from lcsay.ui.pages import page_index


def test_cards_keep_their_height_in_the_frame_right_after_a_toggle(qtbot, tmp_path, monkeypatch):
    from lcsay.settings import Settings
    from lcsay.ui.main_window import MainWindow

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    win = MainWindow(AppContext(Settings(second_lang_enabled=False)))
    qtbot.addWidget(win)
    win.resize(1100, 760)
    win.show()
    win.show_page(page_index("translate"))
    qtbot.wait(100)
    page = win.current_page
    engine, language = page.findChildren(Card)[:2]
    before, grown_from = engine.height(), language.height()
    for _ in range(2):                                  # 开一次、关一次
        page.second_switch.click()
        QApplication.sendEvent(win, QEvent(QEvent.Type.UpdateRequest))   # 紧接着就重画
        assert engine.height() == before
    assert language.height() == grown_from
    win.allow_close()
