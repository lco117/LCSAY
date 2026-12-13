"""收起设置行时，卡片里别的控件不能先被撑开一帧（看着是整页抖一下）。"""

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea, QVBoxLayout, QWidget

from lcsay.ui.forms import Card


def test_hiding_rows_never_paints_the_stretched_in_between_state(qtbot):
    area = QScrollArea()
    area.setWidgetResizable(True)
    inner = QWidget()
    body = QVBoxLayout(inner)
    card = Card("t")
    top, extra = QLabel("top"), QLabel("\n\n\n")
    card.grid.addWidget(top, 0, 0)
    card.grid.addWidget(extra, 1, 0)
    body.addWidget(card)
    body.addStretch(1)
    area.setWidget(inner)
    area.resize(400, 400)
    qtbot.addWidget(area)
    area.show()
    qtbot.wait(50)
    seen: list[int] = []

    class Watch(QObject):
        def eventFilter(self, _o, event):
            if event.type() == QEvent.Type.Paint:
                seen.append(top.mapTo(area, top.rect().topLeft()).y())
            return False

    watch = Watch()
    for widget in (top, card):
        widget.installEventFilter(watch)
    before = top.mapTo(area, top.rect().topLeft()).y()
    extra.hide()
    for _ in range(5):
        QApplication.processEvents()
    assert set(seen) == {before}
