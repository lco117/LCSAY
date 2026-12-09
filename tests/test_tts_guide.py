"""同声传译开启步骤：示意图两种主题、每种语言都画得出来，对话框带图、能滚动。"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QScrollArea, QWidget

from lcsay import i18n
from lcsay.ui import theme
from lcsay.ui.dialogs.host import OverlayHost
from lcsay.ui.dialogs.tts_guide import show_tts_guide
from lcsay.ui.widgets.voice_flow import VoiceFlowDiagram


@pytest.fixture(autouse=True)
def restore():
    before = theme.current_tokens()
    yield
    theme.set_current_tokens(before)
    i18n.set_language("zh")


@pytest.mark.parametrize("name", ["dark", "light"])
@pytest.mark.parametrize("lang", ["zh", "en", "ja", "ko", "de", "es", "ru"])
def test_diagram_draws_in_both_themes_and_every_language(qtbot, name, lang):
    i18n.set_language(lang)
    theme.set_current_tokens(theme.tokens_for(name))
    widget = VoiceFlowDiagram()
    qtbot.addWidget(widget)
    widget.resize(612, 366)
    image = widget.grab().toImage()
    assert not image.isNull() and image.width() == 612
    corner = image.pixelColor(2, 2)             # 画布角上是空的：深浅主题的底色不同
    centre = image.pixelColor(300, 120)         # LCSAY 方框里有填充
    assert corner != centre


def test_dark_and_light_look_different(qtbot):
    shots = []
    for name in ("dark", "light"):
        theme.set_current_tokens(theme.tokens_for(name))
        widget = VoiceFlowDiagram()
        qtbot.addWidget(widget)
        widget.resize(612, 366)
        shots.append(widget.grab().toImage().pixelColor(300, 120).name())
    assert shots[0] != shots[1]


def test_guide_dialog_holds_the_diagram_and_scrolls_when_the_window_is_small(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.resize(900, 560)
    host = OverlayHost(parent)
    show_tts_guide(host)
    card = host.card
    assert card is not None
    assert card.findChild(VoiceFlowDiagram) is not None
    scroll = card.findChild(QScrollArea)
    assert scroll is not None
    assert card.height() <= parent.height() - 30          # 小窗口里也放得下，按钮不被挤出去
    assert scroll.verticalScrollBar().maximum() > 0       # 放不下的部分靠滚动看
