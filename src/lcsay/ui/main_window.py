"""主窗口：标题栏 + 左侧边栏 + 页面区（提示浮在它下方）+ 底部一行状态点。"""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QGuiApplication,
    QKeySequence,
    QMouseEvent,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .. import APP_TITLE, __version__
from ..highlights import FINDER
from ..i18n import tr
from ..paths import asset_path
from .appicon import app_icon
from .context import AppContext
from .controllers import ensure_controllers
from .dialogs.host import OverlayHost
from .forms import settle_layout
from .mic_watch import mic_text
from .pages import NARROW_PAGES, PAGES, Page, build_page, page_index
from .quick_actions import quick_actions
from .theme import Tokens
from .widgets.bubble import tips
from .widgets.finder import Entry, Finder, alive, scan
from .widgets.sidebar import Sidebar
from .widgets.statusdot import StatusDot
from .widgets.toast import Toast
from .widgets.wallpaper import WallpaperContent
from .window import FramelessWindow, TitleBar

log = logging.getLogger("ui.main")

#: 启动后预排版页面，两页之间歇这么久，不堵住界面
WARM_STEP_MS = 60
#: Linux 上的字体比 Segoe UI 宽，德语、俄语的页面要多一点地方
MIN_SIZE = (1080 if sys.platform == "linux" else 1000, 700)
DEFAULT_SIZE = (1200, 820)
STATUS_BAR_HEIGHT = 28
#: (探测项, 圆点旁的短标签, 点了跳到哪一页)
STATUS_DOTS = (("osc", "OSC", "output/osc"), ("asr", "识别", "asr/model"),
               ("mt", "翻译", "translate/engine"), ("mic", "麦克风", "asr/mic"),
               ("vr", "SteamVR", "vr/steamvr"))


def nav_groups() -> dict[int, str]:
    """侧边栏分组标题：插在每组第一页的前面。"""
    groups: dict[int, str] = {}
    previous = ""
    for index, spec in enumerate(PAGES):
        if spec.group and spec.group != previous:
            groups[index] = tr(spec.group)
        previous = spec.group
    return groups


_INPUTS = (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox, QComboBox)


def _blur_input(within: QWidget) -> None:
    """焦点停在 `within` 里的某个输入框上就拿掉。"""
    focus = QApplication.focusWidget()
    if isinstance(focus, _INPUTS) and within.isAncestorOf(focus):
        focus.clearFocus()


class PageList:
    """按 `PAGES` 顺序排的页面，第一次取到哪页才建哪页（启动时只建首页）。

    没建的页在 `stack` 里是空白占位，序号始终和 `PAGES` 对得上。
    """

    def __init__(self, ctx: AppContext, stack: QStackedWidget) -> None:
        self.ctx = ctx
        self.stack = stack
        self._pages: list[Page | None] = [None] * len(PAGES)
        for _spec in PAGES:
            stack.addWidget(QWidget(stack))

    def __len__(self) -> int:
        return len(self._pages)

    def __getitem__(self, index: int) -> Page:
        page = self._pages[index]
        if page is None:
            index %= len(PAGES)
            page = build_page(self.ctx, PAGES[index], self.stack)
            placeholder = self.stack.widget(index)
            assert placeholder is not None
            current = self.stack.currentIndex()
            self.stack.insertWidget(index, page)
            self.stack.removeWidget(placeholder)
            placeholder.deleteLater()
            self.stack.setCurrentIndex(current)
            self._pages[index] = page
        return page

    def built(self, key: str) -> bool:
        return self._pages[page_index(key)] is not None

    def clear(self) -> None:
        """拆掉全部页面和占位。"""
        while self.stack.count():
            widget = self.stack.widget(0)
            assert widget is not None
            self.stack.removeWidget(widget)
            widget.deleteLater()
        self._pages = []


def theme_text(tokens: Tokens) -> str:
    return tr("主题：{label}", label=tr(tokens.label))


class MainWindow(FramelessWindow):
    """`close_requested`：用户点了关闭（由 app 决定是收进托盘还是退出）。"""

    close_requested = Signal()

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        tips()                                  # 悬浮说明全应用换成气泡
        self.ctx = ctx
        self.setWindowTitle(f"{tr(APP_TITLE)} v{__version__}")
        self.setMinimumSize(*MIN_SIZE)
        self._allow_close = False
        #: 新手引导开着：它自己管翻页和 Esc，设置搜索、换页快捷键先停用
        self.guided = False

        icon = QPixmap(str(asset_path("lcsay.png")))
        if not icon.isNull():
            self.setWindowIcon(app_icon())

        root = WallpaperContent(self)           # 整个窗口的底：纯色，或铺满全窗口的背景图
        self.root_wall = root
        root.setObjectName("Root")
        root.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(root)
        column = QVBoxLayout(root)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)

        self.title_bar = TitleBar(self, self.windowTitle(), icon, ctx.tokens,
                                  theme_text(ctx.tokens))
        self.title_bar.theme_clicked.connect(ctx.cycle_theme)
        self.set_caption(self.title_bar)
        column.addWidget(self.title_bar)

        body = QWidget(root)
        row = QHBoxLayout(body)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        column.addWidget(body, 1)

        self.sidebar = Sidebar([(spec.icon, tr(spec.label)) for spec in PAGES], ctx.tokens,
                               groups=nav_groups(), shut=str(ctx.settings.nav_shut))
        self.sidebar.shut_changed.connect(self._save_nav_shut)
        self.sidebar.current_changed.connect(self.show_page)
        self.title_bar.sidebar_clicked.connect(self.sidebar.toggle_collapsed)
        self.sidebar.collapsed_changed.connect(self.title_bar.set_sidebar_collapsed)
        row.addWidget(self.sidebar)

        content = WallpaperContent(body)
        self.content = content
        content.setObjectName("Content")
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        content_col = QVBoxLayout(content)
        content_col.setContentsMargins(0, 0, 0, 0)
        content_col.setSpacing(0)
        self.stack = QStackedWidget(content)
        self.stack.setObjectName("Pages")
        content_col.addWidget(self.stack, 1)
        row.addWidget(content, 1)

        self.status_bar = QWidget(root)
        self.status_bar.setObjectName("StatusStrip")
        self.status_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.status_bar.setFixedHeight(STATUS_BAR_HEIGHT)
        column.addWidget(self.status_bar)

        self.body_area = body                   # 向导卡片、更新提示卡贴在它上面
        # 浮层只盖标题栏以下：遮罩出来时窗口按钮照样能点
        self.host = OverlayHost(body)
        ctx.host = self.host
        self.toast = Toast(body, content)
        self.finder = Finder(body)
        self.finder.picked.connect(self._go_to_entry)
        self.finder.last = self._in_history
        self.title_bar.search_clicked.connect(self.toggle_finder)
        for keys, run in (("Ctrl+K", self.toggle_finder), ("Ctrl+F", self.find_here),
                          ("Ctrl+Tab", lambda: self.step_page(1)),
                          ("Ctrl+Shift+Tab", lambda: self.step_page(-1))):
            QShortcut(QKeySequence(keys), self).activated.connect(run)

        self.pages = self._new_pages()
        self._build_status()
        self.sidebar.set_current(0, animate=False)
        self.stack.setCurrentIndex(0)

        ctx.theme_changed.connect(self._on_theme)
        wallpaper_keys = ("bg_image", "bg_dim", "bg_cover_all", "bg_side_opacity",
                          "bg_card_opacity")
        ctx.settings_changed.connect(
            lambda key: self.apply_wallpaper() if key in wallpaper_keys else None)
        if ctx.settings.bg_image:
            self.apply_wallpaper()
        self.set_dark_frame(ctx.tokens.is_dark)
        ctx.rebuild_requested.connect(self.rebuild_pages)
        ctx.status.connect(self.set_status)
        ctx.offered.connect(self.toast.show_text)
        ctx.navigate.connect(self.show_page_key)
        ctx.show_setting.connect(self.show_setting)
        ctx.bridge.state.connect(self._on_state)
        self._place_initially()

    # ---------- 页面 ----------
    def _new_pages(self) -> PageList:
        pages = PageList(self.ctx, self.stack)
        pages[0]                                # 首页要从一开始就收字幕和气泡事件
        self.stack.setCurrentIndex(0)
        return pages

    def rebuild_pages(self) -> None:
        """扔掉建过的页面（换界面语言、加了自定义语言之后）。停在原来那一页。

        换主题不走这里：QSS 一换全窗口自动重绘，不用重建。
        """
        index = max(0, self.stack.currentIndex())
        scroll = None
        old_area = self.pages[index].scroll_area
        if old_area is not None:
            scroll = old_area.verticalScrollBar().value()
        self.ctx.reset_collectors()
        self.pages.clear()
        self.pages = self._new_pages()
        self.pages[index]
        self.stack.setCurrentIndex(index)
        self.sidebar.set_labels([tr(spec.label) for spec in PAGES], nav_groups())
        self._relabel_status()
        self.setWindowTitle(f"{tr(APP_TITLE)} v{__version__}")
        self.title_bar.title_label.setText(self.windowTitle())
        self.title_bar.set_theme(self.ctx.tokens, theme_text(self.ctx.tokens))
        new_area = self.pages[index].scroll_area
        if scroll is not None and new_area is not None:
            new_area.verticalScrollBar().setValue(scroll)

    # ---------- 状态点 ----------
    def _build_status(self) -> None:
        ensure_controllers(self.ctx)
        assert self.ctx.health is not None
        self.dots: dict[str, StatusDot] = {}
        strip = QHBoxLayout(self.status_bar)
        strip.setContentsMargins(8, 0, 8, 0)
        strip.setSpacing(4)
        for name, label, page in STATUS_DOTS:
            dot = StatusDot(label, self.status_bar)
            dot.clicked.connect(lambda _c=False, n=name, k=page: self._on_dot(n, k))
            self.dots[name] = dot
            strip.addWidget(dot)
        strip.addStretch(1)
        #: 上一段话的发送统计：常驻在右下角，不弹出来挡视线
        self.sent_label = QLabel("", self.status_bar)
        self.sent_label.setProperty("role", "dim")
        strip.addWidget(self.sent_label)
        #: VRChat 麦克风对不上时顶掉发送统计，点了去「同声传译」页
        self.mic_alert = QPushButton("", self.status_bar)
        self.mic_alert.setProperty("kind", "alert")
        self.mic_alert.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_alert.clicked.connect(lambda _c=False: self.ctx.navigate.emit("interpret"))
        self.mic_alert.hide()
        strip.addWidget(self.mic_alert)
        assert self.ctx.mic_watch is not None
        self.ctx.mic_watch.changed.connect(self._show_mic_alert)
        self.ctx.health.changed.connect(self._refresh_dots)
        self.ctx.saved.connect(self._refresh_vr_dot)
        self._refresh_dots()
        self._refresh_vr_dot()

    def _relabel_status(self) -> None:
        for name, label, _page in STATUS_DOTS:
            self.dots[name].set_label(label)
        self._show_mic_alert()

    def _show_mic_alert(self) -> None:
        watch = self.ctx.mic_watch
        assert watch is not None
        short, full = mic_text(watch.kind, watch.name)
        self.mic_alert.setText(short)
        self.mic_alert.setToolTip(full)
        self.mic_alert.setVisible(bool(short))
        self.sent_label.setVisible(not short)

    def _refresh_dots(self) -> None:
        assert self.ctx.health is not None
        for name, dot in self.dots.items():
            dot.set_probe(self.ctx.health.probes[name])

    def _refresh_vr_dot(self) -> None:
        """SteamVR 那一行只在开了 VR 功能时出现。"""
        self.dots["vr"].setVisible(self.ctx.settings.vr_enabled)

    def _on_dot(self, name: str, page: str) -> None:
        """点圆点：重探一次，并跳到能改它的那一页。"""
        assert self.ctx.health is not None
        if name == "mt":
            self.ctx.health.check_translation()
        if name == "vr" and self.ctx.vr is not None:
            self.ctx.vr.retry()
        self.ctx.health.refresh()
        self.show_page_key(page)

    @property
    def current_page(self) -> Page:
        return self.pages[self.stack.currentIndex()]

    def _save_nav_shut(self, shut: str) -> None:
        self.ctx.settings.nav_shut = shut
        self.ctx.schedule_save()

    def show_page(self, index: int) -> None:
        if not 0 <= index < len(self.pages) or index == self.stack.currentIndex():
            return
        self.sidebar.set_current(index)
        _blur_input(self.current_page)          # 否则下次回到这页，Qt 会把焦点还给那个输入框
        page = self.pages[index]
        self.stack.setCurrentIndex(index)
        try:
            page.on_shown()
        except Exception as exc:                # noqa: BLE001 - 一页出错不该卡住切页
            log.info("页面刷新失败（%s）：%s", page.spec.key, exc)

    def show_page_key(self, key: str) -> None:
        key, _, sub = key.partition("/")
        self.show_page(page_index(key))
        if sub and page_index(key) >= 0:
            self.pages[page_index(key)].show_sub(sub)

    # ---------- 设置搜索、键盘切页 ----------
    def toggle_finder(self) -> None:
        if self.finder.isVisible():
            self.finder.close_finder()
        elif not self._busy_above():
            _blur_input(self)
            self.finder.open_with(self._entries())
            self._fill_finder()

    def _busy_above(self) -> bool:
        """有对话框或新手引导开着：搜索层不盖上去，也不换页。"""
        return self.host.active or self.guided

    def _entries(self) -> list[Entry]:
        """搜索目录：全部页面和操作，加上建好的设置页里的每一项。"""
        found = quick_actions(self.ctx)
        for index, spec in enumerate(PAGES):
            label = tr(spec.label)
            found.append(Entry(label, spec.key, spec.icon, label))
            if spec.key in NARROW_PAGES and self.pages.built(spec.key):
                found += scan(self.pages[index], spec.key, spec.icon, label)
        return found

    def _in_history(self, text: str) -> Entry | None:
        """搜索结果的最后一条：拿这几个字去会话历史里搜。"""
        if getattr(self.ctx.engine, "journal", None) is None:
            return None
        return Entry(tr("在会话历史里搜「{query}」", query=text), "history", "history",
                     tr("会话历史"), run=lambda: self.search_history(text))

    def search_history(self, text: str) -> None:
        from .pages.history import HistoryPage

        self.show_page_key("history")
        page = self.current_page
        if isinstance(page, HistoryPage):
            page.search_for(text)

    def _fill_finder(self) -> None:
        """刚启动就搜：没建的设置页一页页补上，每补一页目录就更全。"""
        if not self.finder.isVisible():
            return
        for spec in PAGES:
            if spec.key in NARROW_PAGES and not self.pages.built(spec.key):
                self.pages[page_index(spec.key)]
                self.finder.set_entries(self._entries())
                QTimer.singleShot(0, self, self._fill_finder)
                return

    def _go_to_entry(self, entry: Entry) -> None:
        if entry.run is not None:
            entry.run()
            return
        self.show_page_key(entry.page)
        target = entry.target
        if target is None or not alive(target) or self.current_page.reveal(target):
            return
        self.ctx.flash(tr("「{name}」现在没有显示：要先打开这一页里和它相关的开关或选项",
                          name=entry.title))

    def show_setting(self, page: str, name: str = "") -> None:
        """跳到某一页的某一项设置，圈出来。`name` 是它在界面上的字；找不到就只翻到那一页。"""
        if page == FINDER:
            self.toggle_finder()
            return
        self.show_page_key(page)
        index = page_index(page)
        if not name or index < 0:
            return
        spec = PAGES[index]
        for entry in scan(self.pages[index], spec.key, spec.icon, tr(spec.label)):
            if entry.title == name:
                self._go_to_entry(entry)
                return

    def find_here(self) -> None:
        """Ctrl+F：这一页自己有搜索框就用它，否则搜设置。"""
        if self._busy_above() or self.finder.isVisible():
            return
        box = self.current_page.search_box()
        if box is None:
            self.toggle_finder()
            return
        box.setFocus(Qt.FocusReason.ShortcutFocusReason)
        box.selectAll()

    def step_page(self, step: int) -> None:
        if not self._busy_above() and not self.finder.isVisible():
            self.show_page((self.stack.currentIndex() + step) % len(self.pages))

    def warm_pages(self, index: int = 0) -> None:
        """启动后趁空闲把各页先排一遍版，第一次切过去就不用现做。一次一页。"""
        if index >= len(self.pages):
            return
        page = self.pages[index]
        if page is not self.current_page:
            page.resize(self.stack.size())
            page.grab()
            page.warm()
        QTimer.singleShot(WARM_STEP_MS, self, lambda: self.warm_pages(index + 1))

    def _on_state(self, state: dict) -> None:
        # 投在 VR 仪表盘里时，电脑上收进托盘也照样要刷新
        if (self.isMinimized() or not self.isVisible()) and not self.property("mirrored"):
            return
        if self.ctx.health is not None:         # 状态点每一页都看得见：到点就重探
            self.ctx.health.tick()
        try:
            self.current_page.on_state(state)
        except Exception as exc:                # noqa: BLE001
            log.debug("页面状态刷新失败：%s", exc)

    # ---------- 提示 ----------
    def set_status(self, text: str) -> None:
        self.toast.show_text(tr(text) if text else "")

    # ---------- 主题 ----------
    def apply_wallpaper(self) -> None:
        """按设置里的背景图重画内容区（没图或读不出来就是纯色）。"""
        from .theme import set_wallpaper

        s = self.ctx.settings
        cover = bool(s.bg_cover_all) and bool(s.bg_image)
        # 铺满全窗口：图由最外层画，内容区什么都不画；否则只有内容区画
        on_root = self.root_wall.set_wallpaper(s.bg_image if cover else "", s.bg_dim)
        on_content = self.content.set_wallpaper("" if cover else s.bg_image, s.bg_dim,
                                                passthrough=on_root)
        set_wallpaper(on_root or on_content, cover_all=on_root,
                      side=s.bg_side_opacity, card=s.bg_card_opacity)
        self.ctx.theme_changed.emit(self.ctx.tokens)       # 样式表跟着换一遍

    def _on_theme(self, tokens: Tokens) -> None:
        self.content.update()
        self.set_dark_frame(tokens.is_dark)
        self.title_bar.set_theme(tokens, theme_text(tokens))
        self.sidebar.set_tokens(tokens)
        for dot in self.dots.values():
            dot.update()

    # ---------- 焦点 ----------
    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.UpdateRequest:
            settle_layout()                     # 先排完版再画，整页不抖
        return super().event(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        # 空白、卡片、文字都不接焦点，点击一路传到这里：让输入框失焦
        _blur_input(self)
        super().mousePressEvent(event)

    # ---------- 位置 / 关闭 ----------
    def _place_initially(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(*DEFAULT_SIZE)
            return
        area = screen.availableGeometry()
        # 界面放大后屏幕可能装不下最小尺寸
        self.setMinimumSize(min(MIN_SIZE[0], area.width()), min(MIN_SIZE[1], area.height()))
        width = min(DEFAULT_SIZE[0], max(MIN_SIZE[0], area.width() - 80), area.width())
        height = min(DEFAULT_SIZE[1], max(MIN_SIZE[1], area.height() - 80), area.height())
        self.resize(width, height)
        self.move(area.x() + (area.width() - width) // 2,
                  area.y() + (area.height() - height) // 2)

    def allow_close(self) -> None:
        """真正退出前调用：之后的 close() 不再被拦下。"""
        self._allow_close = True

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._allow_close:
            event.accept()
            return
        event.ignore()
        self.close_requested.emit()
