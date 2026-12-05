"""悬浮说明气泡：一进去就出、浮在目标上方、分块的跟着鼠标、问号移开就收。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QEnterEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QPushButton, QVBoxLayout, QWidget

from lcsay.ui.history.common import ActivityBars, AvatarStack, ShareBar, avatar_text
from lcsay.ui.widgets.bubble import tips
from lcsay.ui.widgets.controls import HelpDot


@pytest.fixture
def box(qtbot):
    manager = tips()
    window = QWidget()
    QVBoxLayout(window)
    qtbot.addWidget(window)
    window.resize(400, 200)
    window.move(200, 300)
    window.show()
    yield window
    manager.hide()


def enter(widget: QWidget) -> None:
    at = QPointF(1, 1)
    QApplication.sendEvent(widget, QEnterEvent(at, at, at))


def leave(widget: QWidget) -> None:
    QApplication.sendEvent(widget, QEvent(QEvent.Type.Leave))


def move(widget: QWidget, x: int) -> None:
    at = QPointF(x, 4)
    QApplication.sendEvent(widget, QMouseEvent(
        QEvent.Type.MouseMove, at, widget.mapToGlobal(at), Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))


def test_tooltip_appears_at_once_above_the_widget(box):
    button = QPushButton("OSC", box)
    button.setToolTip("OSC · 没运行")
    box.layout().addWidget(button)
    QApplication.processEvents()
    enter(button)
    bubble = tips().bubble
    assert bubble.isVisible() and bubble.text() == "OSC · 没运行"       # 不等延时
    assert bubble.above
    assert bubble.geometry().bottom() < button.mapToGlobal(QPoint(0, 0)).y()    # 不盖住它
    button.setToolTip("OSC · 好了")
    assert bubble.text() == "OSC · 好了"
    leave(button)
    assert not bubble.isVisible()
    enter(button)
    button.hide()
    assert not bubble.isVisible()


def test_reentering_an_ancestor_does_not_drop_the_tip(box, monkeypatch):
    from lcsay.ui.widgets import bubble as module

    button = QPushButton("OSC", box)
    button.setToolTip("说明")
    box.layout().addWidget(button)
    QApplication.processEvents()
    enter(button)
    monkeypatch.setattr(module, "_under_cursor", lambda _w: True)
    enter(box)                              # 弹窗口时系统会补发外层的进入
    assert tips().showing(button)
    monkeypatch.setattr(module, "_under_cursor", lambda _w: False)
    enter(box)
    assert not tips().showing(button)


def test_each_face_and_bar_has_its_own_tip(box):
    faces = AvatarStack([("我", "#4da3ff"), ("J", "#2fb67f")], 24, box, step=0.8,
                        tips=["我 2 句", "Juke 63 句"])
    bars = ActivityBars([[(1.0, "#4da3ff")], []], box, tips=["第一段", "第二段"])
    share = ShareBar([(3.0, "#4da3ff"), (1.0, "#2fb67f")], box, tips=["甲", "乙"])
    for widget in (faces, bars, share):
        box.layout().addWidget(widget)
    QApplication.processEvents()
    bubble = tips().bubble
    move(faces, 4)
    assert bubble.text() == "我 2 句"
    move(faces, 30)
    assert bubble.text() == "Juke 63 句"
    move(bars, bars.width() - 2)
    assert bubble.text() == "第二段" and bars.hover == 1
    leave(bars)
    assert bars.hover == -1 and not bubble.isVisible()
    move(share, share.width() - 2)
    assert bubble.text() == "乙"
    move(share, 2)
    assert bubble.text() == "甲"


def test_help_dot_tip_goes_away_on_leave_or_click_elsewhere(box, qtbot):
    dot = HelpDot("监听设备", box)
    other = QPushButton("别处", box)
    box.layout().addWidget(dot)
    box.layout().addWidget(other)
    QApplication.processEvents()
    manager = tips()
    qtbot.mouseClick(dot, Qt.MouseButton.LeftButton)
    assert manager.showing(dot)
    leave(dot)
    assert not manager.showing(dot) and not manager.bubble.isVisible()
    qtbot.mouseClick(dot, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(other, Qt.MouseButton.LeftButton)
    assert not manager.bubble.isVisible()


def test_latin_names_use_their_initial():
    names = ("Juke", "juke", "阿月", "我", "")
    assert [avatar_text(x) for x in names] == ["J", "J", "月", "我", "?"]
