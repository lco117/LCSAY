"""Qt 主窗口骨架：侧边栏、切页、主题、状态栏分档。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.main_window import MainWindow
from lcsay.ui.pages import PAGES, page_index
from lcsay.ui.pages.home import ChannelCard
from lcsay.ui.theme import build_qss, tokens_for
from lcsay.ui.widgets.pills import PillButton


@pytest.fixture()
def window(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    ctx = AppContext(Settings(theme="dark", ui_lang="zh", nav_shut=""))
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    yield win
    win.allow_close()
    win.close()
    set_language(previous)


def test_sidebar_tabs(window):
    labels = [label for _icon, label in window.sidebar._items]
    assert labels == ["首页", "会话历史", "统计", "语音识别", "扬声器通道", "同声传译",
                      "热词与规则",
                      "屏幕翻译", "翻译服务", "发送与悬浮条", "气泡看板", "注音",
                      "VR 头显", "译译", "音效包", "插件", "日志", "通用与关于"]
    assert window.stack.count() == len(PAGES) == 18


def test_pages_are_built_on_first_visit(window):
    assert [spec.key for spec in PAGES if window.pages.built(spec.key)] == ["home"]
    window.show_page_key("log")
    assert window.pages.built("log") and not window.pages.built("asr")
    assert window.current_page is window.pages[page_index("log")]
    assert window.stack.count() == len(PAGES)
    window.rebuild_pages()
    assert window.stack.currentIndex() == page_index("log")
    assert [spec.key for spec in PAGES if window.pages.built(spec.key)] == ["home", "log"]
    assert window.stack.count() == len(PAGES)
    for index, spec in enumerate(PAGES):        # 倒着建、跳着建，序号都要对得上
        assert window.pages[index].spec == spec
        assert window.stack.indexOf(window.pages[index]) == index


def test_click_switches_page(window, qtbot):
    window.show()
    qtbot.waitExposed(window)
    window.sidebar.buttons[page_index("log")].click()
    assert window.stack.currentIndex() == page_index("log")
    assert window.sidebar.index == page_index("log")
    assert window.sidebar.buttons[page_index("log")].property("active") == "true"


def test_sidebar_group_headers(window):
    headers = window.sidebar.headers
    assert {PAGES[i].key: h.text() for i, h in headers.items()} == {
        "asr": "▾ 识别与翻译", "output": "▾ 显示与发送", "plugins": "▾ 软件"}
    assert [spec.group for spec in PAGES[:min(headers)]] == ["", "", ""]
    window.sidebar.set_collapsed(True, animate=False)
    assert all(h.text() == "" for h in headers.values())


def test_title_bar_button_toggles_sidebar(window):
    window.title_bar.sidebar_button.click()
    assert window.sidebar.collapsed
    window.title_bar.sidebar_button.click()
    assert not window.sidebar.collapsed


def test_sidebar_collapse_hides_text(window, qtbot):
    window.sidebar.set_collapsed(True, animate=False)
    assert all(button.text() == "" for button in window.sidebar.buttons)
    assert window.sidebar.width() == 64
    window.sidebar.set_collapsed(False, animate=False)
    assert window.sidebar.buttons[0].text().strip() == "首页"


def test_theme_cycle_updates_title(window):
    ctx = window.ctx
    assert ctx.tokens.name == "dark"
    ctx.cycle_theme()
    assert ctx.tokens.name == "light"
    assert ctx.settings.theme == "light"
    assert window.title_bar.theme_button.toolTip() == "主题：浅色"


def test_status_level(window):
    window.set_status("保存失败")
    assert window.toast.property("level") == "error" and not window.toast.isHidden()
    window.set_status("请先加载模型")
    assert window.toast.property("level") == "warn"
    window.set_status("模型已下载完成")
    assert window.toast.property("level") == "info"
    window.set_status("")
    assert window.toast.isHidden()
    ran: list[bool] = []
    window.ctx.offer("已标为 阿月", "撤销", lambda: ran.append(True))
    assert not window.toast.button.isHidden()
    window.toast.button.click()
    assert ran == [True] and window.toast.isHidden()
    window.ctx.offer("已标为 阿月", "撤销", lambda: ran.append(True))
    window.set_status("别的消息")
    assert window.toast.button.isHidden()


def test_close_is_intercepted(window, qtbot):
    window.show()
    with qtbot.waitSignal(window.close_requested, timeout=1000):
        window.close()
    assert window.isVisible()


@pytest.mark.parametrize("name", ["dark", "light"])
def test_qss_builds(name):
    qss = build_qss(tokens_for(name))
    assert "QWidget#Sidebar" in qss
    assert tokens_for(name).accent in qss


@pytest.mark.parametrize("lang", ["zh", "de", "ru"])
def test_pages_fit_the_minimum_window(qtbot, tmp_path, monkeypatch, lang):
    """横向滚动是关着的：窗口缩到最小时，任何一页都不能比可视区宽（否则右边直接被裁掉）。"""
    from lcsay.ui.app import _load_fonts
    from lcsay.ui.controllers import ensure_controllers
    from lcsay.ui.main_window import MIN_SIZE

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language(lang)
    app = QApplication.instance()
    old_font, old_sheet = app.font(), app.styleSheet()
    font = QFont(_load_fonts())
    font.setPixelSize(13)
    app.setFont(font)
    ctx = AppContext(Settings(theme="dark", ui_lang=lang, speaker_pin=False, nav_shut="",
                              ocr_enabled=True, hotword_enabled=True))  # 关着时整块藏起，量不到
    app.setStyleSheet(build_qss(ctx.tokens))
    ensure_controllers(ctx)
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    try:
        win.resize(*MIN_SIZE)
        win.show()
        qtbot.waitExposed(win)
        for index, spec in enumerate(PAGES):
            win.show_page(index)
            qtbot.wait(10)
            area = win.current_page.scroll_area
            if area is not None:
                need = area.widget().minimumSizeHint().width()
                assert need <= area.viewport().width(), (lang, spec.key, need)
    finally:
        win.allow_close()
        win.close()
        app.setFont(old_font)
        app.setStyleSheet(old_sheet)
        set_language(previous)



def test_speaker_settings_live_on_their_own_page(window):
    asr = window.pages[page_index("asr")]
    speaker = window.pages[page_index("speaker")]
    speaker.window_form.widgets["speaker_pin_font_size"].setValue(20)
    assert window.ctx.settings.speaker_pin_font_size == 20
    speaker._reset_pin_style()
    box = speaker.window_form.widgets["speaker_pin_font_size"]
    assert box.value() == window.ctx.settings.speaker_pin_font_size != 20
    assert not hasattr(asr, "speaker_card")


@pytest.mark.parametrize("lang", ["zh", "en", "de", "es", "ja", "ko", "ru"])
def test_sidebar_titles_are_not_clipped(qtbot, tmp_path, monkeypatch, lang):
    from lcsay.ui.app import _load_fonts

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language(lang)
    app = QApplication.instance()
    old_font, old_sheet = app.font(), app.styleSheet()
    font = QFont(_load_fonts())
    font.setPixelSize(13)
    app.setFont(font)
    ctx = AppContext(Settings(theme="dark", ui_lang=lang, speaker_pin=False, nav_shut=""))
    app.setStyleSheet(build_qss(ctx.tokens))
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    try:
        win.show()
        qtbot.waitExposed(win)
        for button, (_icon, label) in zip(win.sidebar.buttons, win.sidebar._items, strict=True):
            assert button.text().strip() == label.replace("&", "&&")
            assert button.sizeHint().width() <= button.width(), (lang, label)
    finally:
        win.allow_close()
        win.close()
        app.setFont(old_font)
        app.setStyleSheet(old_sheet)
        set_language(previous)


def test_bilingual_toggle_never_moves_the_channel_card(qtbot):
    """只量最终高度不够：中间帧撑高过一次，下面整块就跟着跳。

    只建一张卡：整页里扬声器那张的设备扫描是异步的，会自己改行高。
    """
    heights: list[int] = []

    class Watch(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.Resize:
                heights.append(obj.height())
            return False

    host = QWidget()
    qtbot.addWidget(host)
    column = QVBoxLayout(host)
    card = ChannelCard("mic", "麦克风（我说的话）", PillButton("风格", host), parent=host)
    card.state.setText("VRChat 静音联动（默认）")
    column.addWidget(card)
    column.addStretch(1)
    card.set_second(False)
    host.resize(480, 400)
    host.show()
    qtbot.wait(50)
    before = card.height()
    watch = Watch()
    card.installEventFilter(watch)
    for on in (True, False, True, False):
        card.set_second(on)
        qtbot.wait(50)
        assert card.height() == before
    assert set(heights) <= {before}


GROUP_ROW = 40


def test_sidebar_scrolls_on_short_windows(qtbot):
    from lcsay.ui.theme import tokens_for
    from lcsay.ui.widgets.sidebar import Sidebar

    side = Sidebar([("home", f"页 {n}") for n in range(16)], tokens_for("dark"))
    qtbot.addWidget(side)
    side.resize(side.width(), 260)
    side.show()
    bar = side._scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    side.set_current(15, animate=False)             # 跳到最后一页：要滚得到
    assert bar.value() > 0
    side.set_current(0, animate=False)
    assert bar.value() < GROUP_ROW
    assert bar.property("shown") == "false"         # 鼠标不在侧边栏时看不见
    QApplication.sendEvent(side, QEvent(QEvent.Type.Enter))
    assert bar.property("shown") == "true"
    QApplication.sendEvent(side, QEvent(QEvent.Type.Leave))
    assert bar.property("shown") == "false"


def test_home_scrolls_instead_of_squashing(window, qtbot):
    """窗口比内容矮时首页要滚，卡片保持自己的高度。"""
    window.setMinimumSize(600, 400)
    window.resize(1000, 460)
    window.show()
    home = window.current_page
    bar = home.scroll_area.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    card = home.speaker_card
    assert card.height() >= card.minimumSizeHint().height()



def test_home_row_shows_tts_ms_only_when_the_line_was_read_aloud():
    from lcsay.ui.pages.home import COLUMNS, row_values

    spoken = row_values({"src": "你好", "dst": "hello", "stt_ms": 300, "translate_ms": 120,
                         "tts_ms": 450})
    silent = row_values({"src": "你好", "dst": "hello", "stt_ms": 300, "translate_ms": 120})
    assert len(spoken) == len(silent) == len(COLUMNS)
    tts = COLUMNS.index("TTS")
    assert spoken[tts] == "450 ms" and silent[tts] == ""


@pytest.fixture(autouse=True)
def _reset_wallpaper():
    """背景图的开关是 theme 模块里的全局状态：测完要还原，别影响后面别的测试的版面。"""
    yield
    from lcsay.ui import theme
    theme.set_wallpaper(False)


def test_background_image_covers_sidebar_and_title_bar_unless_switched_off(window, tmp_path):
    """铺满整个窗口时，侧边栏和标题栏那里也看得到图（半透明底色透出）；关掉则只铺内容区。"""
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication

    picture = tmp_path / "bg.png"
    image = QImage(64, 64, QImage.Format.Format_RGB32)
    image.fill(QColor("#ff0000"))
    image.save(str(picture))
    window.resize(1100, 700)
    window.show()
    s = window.ctx.settings

    def red_at(widget, x: int, y: int) -> int:
        """整窗口渲染后取这个部件里某个空白点的红色分量（部件自己的 grab 不含父层画的图）。"""
        shot = window.grab().toImage()
        point = widget.mapTo(window, QPoint(x, y))
        return QColor(shot.pixel(point.x(), point.y())).red()

    def measure(cover: bool) -> tuple[int, int, int]:
        s.bg_image, s.bg_dim, s.bg_cover_all = str(picture), 40, cover
        window.apply_wallpaper()
        QApplication.instance().setStyleSheet(build_qss(window.ctx.tokens))
        side, bar, body = window.sidebar, window.title_bar, window.content
        return (red_at(side, side.width() // 2, side.height() - 8),
                red_at(bar, bar.search_button.x() - 20, 20),       # 标题和搜索框之间的空白
                red_at(body, body.width() - 12, 12))

    covered, plain = measure(True), measure(False)
    assert covered[0] > plain[0] + 40 and covered[1] > plain[1] + 40    # 侧边栏、标题栏透出图
    assert covered[2] > 60 and plain[2] > 60                            # 内容区两种都有图


def test_background_opacity_sliders_change_how_much_image_shows_through(window, tmp_path):
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication

    picture = tmp_path / "bg.png"
    image = QImage(64, 64, QImage.Format.Format_RGB32)
    image.fill(QColor("#ff0000"))
    image.save(str(picture))
    window.resize(1100, 700)
    window.show()
    s = window.ctx.settings
    s.bg_image, s.bg_dim, s.bg_cover_all = str(picture), 40, True

    def sidebar_red(opacity: int) -> int:
        s.bg_side_opacity = opacity
        window.apply_wallpaper()
        QApplication.instance().setStyleSheet(build_qss(window.ctx.tokens))
        shot = window.grab().toImage()
        side = window.sidebar
        point = side.mapTo(window, QPoint(side.width() // 2, side.height() - 8))
        return QColor(shot.pixel(point.x(), point.y())).red()

    assert sidebar_red(0) > sidebar_red(60) > sidebar_red(100)
    s.bg_side_opacity = 150                                # 越界的值会被夹回 0–100
    s.bg_card_opacity = -5
    s.normalize()
    assert (s.bg_side_opacity, s.bg_card_opacity) == (100, 0)


def test_sidebar_group_folds_and_remembers(window):
    side = window.sidebar
    first = min(side.headers)
    shut = []
    side.shut_changed.connect(shut.append)
    side.headers[first].clicked.emit()                    # 点分组标题：藏起这一组的页签
    assert shut == [str(first)] and side.headers[first].text().startswith("▸")
    assert all(side.buttons[i].isHidden() for i in side._members(first))
    side.set_current(first)                               # 跳进折起来的分组：自动展开
    assert not side.headers[first].shut


def test_folds_survive_icon_mode_and_the_bar_stays_on_its_group(window, qtbot):
    side = window.sidebar
    first = min(side.headers)
    side.set_current(first)
    side.headers[first].clicked.emit()                    # 当前页所在的分组折起来
    qtbot.wait(30)
    assert side.buttons[first].isHidden()
    head = side.headers[first].geometry()
    assert abs(side._indicator_y() - (head.y() + (head.height() - 22) // 2)) <= 12
    side.set_collapsed(True, animate=False)               # 窄栏：图标全显示
    assert not side.buttons[first].isHidden()
    side.set_collapsed(False, animate=False)              # 变回宽栏：折叠还在
    assert side.headers[first].shut and side.buttons[first].isHidden()
