"""十七个页面。顺序：首页 / 会话历史 / 统计，然后是识别与翻译、显示与发送、软件三组。"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ..context import AppContext


@dataclass(frozen=True)
class PageSpec:
    key: str        # 内部键（不随语言变）
    icon: str       # ui.icons 里的图标名
    label: str      # 中文原文，显示时过 tr()
    group: str = ""  # 侧边栏分组标题（中文原文）；空 = 不归组


RECOGNIZE_GROUP = "识别与翻译"
SEND_GROUP = "显示与发送"
APP_GROUP = "软件"

PAGES: tuple[PageSpec, ...] = (
    PageSpec("home", "home", "首页"),
    PageSpec("history", "history", "会话历史"),
    PageSpec("stats", "stats", "统计"),
    PageSpec("asr", "asr", "语音识别", RECOGNIZE_GROUP),
    PageSpec("speaker", "speaker", "扬声器通道", RECOGNIZE_GROUP),
    PageSpec("interpret", "interpret", "同声传译", RECOGNIZE_GROUP),
    PageSpec("hotwords", "hotwords", "热词与规则", RECOGNIZE_GROUP),
    PageSpec("ocr", "ocr", "屏幕翻译", RECOGNIZE_GROUP),
    PageSpec("translate", "translate", "翻译服务", RECOGNIZE_GROUP),
    PageSpec("output", "output", "发送与悬浮条", SEND_GROUP),
    PageSpec("board", "board", "气泡看板", SEND_GROUP),
    PageSpec("annotate", "annotate", "注音", SEND_GROUP),
    PageSpec("vr", "vr", "VR 头显", SEND_GROUP),
    PageSpec("pet", "pet", "译译", SEND_GROUP),
    PageSpec("sounds", "sounds", "音效包", SEND_GROUP),
    PageSpec("plugins", "plugins", "插件", APP_GROUP),
    PageSpec("log", "log", "日志", APP_GROUP),
    PageSpec("about", "about", "通用与关于", APP_GROUP),
)


def page_index(key: str) -> int:
    for index, spec in enumerate(PAGES):
        if spec.key == key:
            return index
    return -1


#: 设置类页面的内容最宽这么多（像素），窗口再宽就居中，控件不至于挤在左边一小条
CONTENT_MAX_W = 860
NARROW_PAGES = frozenset({"asr", "speaker", "interpret", "hotwords", "ocr", "translate",
                          "output", "board", "annotate", "vr", "pet", "sounds", "plugins", "about"})
#: 带表格和图表的页面放得宽一些；会话历史自己按这个宽度留边（它不是滚动页）
WIDE_MAX_W = 1100
WIDE_PAGES = frozenset({"home", "stats"})


PAGE_PAD_V = 22


def _keep_scrollbar(scroll: QScrollArea) -> None:
    """竖滚动条一直占着位置：展开设置后它冒出来，整页就不会跟着横向挪。没得滚时不画滑块。"""
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
    bar = scroll.verticalScrollBar()

    def mark(low: int, high: int) -> None:
        bar.setProperty("idle", "true" if high <= low else "false")
        bar.style().unpolish(bar)
        bar.style().polish(bar)

    bar.rangeChanged.connect(mark)
    mark(bar.minimum(), bar.maximum())


class Page(QWidget):
    """页面基类。`scrollable=True` 的页面内容放进滚动区，`body` 是往里加东西的布局。"""

    def __init__(self, ctx: AppContext, spec: PageSpec, scrollable: bool = True,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.spec = spec
        #: 能从别处直接跳到的位置：名字 -> 控件（`navigate` 传「页/名字」）
        self.anchors: dict[str, QWidget] = {}
        self.setObjectName("Page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        inner = QWidget(self)
        self.body = QVBoxLayout(inner)
        self.body.setContentsMargins(26, PAGE_PAD_V, 26, PAGE_PAD_V)
        self.body.setSpacing(14)
        if scrollable:
            scroll = QScrollArea(self)
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setWidget(inner)
            _keep_scrollbar(scroll)
            limit = (CONTENT_MAX_W if spec.key in NARROW_PAGES
                     else WIDE_MAX_W if spec.key in WIDE_PAGES else 0)
            if limit:
                inner.setMaximumWidth(limit + 52)               # 52 = 左右留白
                scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            outer.addWidget(scroll)
            self.scroll_area: QScrollArea | None = scroll
        else:
            outer.addWidget(inner)
            self.scroll_area = None

    def warm(self) -> None:
        """启动后空闲时调一次：把第一次打开时要等的数据先在后台备好。"""

    def on_shown(self) -> None:
        """切到本页时调用（统计页、日志页据此刷新）。"""

    def on_state(self, state: dict) -> None:
        """引擎状态快照（约 30 fps）；只有当前可见的页面会收到。"""

    def search_box(self) -> QLineEdit | None:
        """本页自己的搜索框（Ctrl+F 聚焦它）；没有就返回 None。"""
        return None

    def show_sub(self, name: str) -> None:
        """跳到页内某一处（`navigate` 传「页/名字」）：滚到让它在可视区正中。"""
        target = self.anchors.get(name)
        if target is not None:
            # 页面可能刚建出来、还没排版：等这一拍排完再算位置
            QTimer.singleShot(0, self, lambda: self._center_on(target))

    def reveal(self, target: QWidget) -> bool:
        """滚到页内某个控件并圈出来（设置搜索用）。它现在没显示出来就返回 False。"""
        if not target.isVisibleTo(self):
            return False
        QTimer.singleShot(0, self, lambda: self._reveal_now(target))
        return True

    def _reveal_now(self, target: QWidget) -> None:
        from ..widgets.finder import RowFlash, alive

        area = self.scroll_area
        inner = area.widget() if area is not None else None
        if area is None or inner is None or not alive(target):
            return
        for old in inner.findChildren(RowFlash):
            old.deleteLater()
        # 整张卡片比视野高：对齐卡片顶，标题才看得见
        if target.height() > area.viewport().height() * 2 // 3:
            area.verticalScrollBar().setValue(target.mapTo(inner, target.rect().topLeft()).y() - 14)
        else:
            self._center_on(target)
        RowFlash(target, inner)

    def _center_on(self, target: QWidget) -> None:
        area = self.scroll_area
        if area is None or not target.isVisibleTo(self):
            return
        inner = area.widget()
        assert inner is not None
        self._pad_bottom(0)
        # 刚加删过控件（如软件列表）：把排队等着的排版请求先办完，再量位置
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        self.body.activate()
        middle = target.mapTo(inner, target.rect().center()).y()
        want = max(0, middle - area.viewport().height() // 2)
        # 靠页尾的行下面没东西可滚：临时垫高底部，离开这一页再撤掉
        short = want - max(0, inner.height() - area.viewport().height())
        if short > 0:
            self._pad_bottom(short)
        area.verticalScrollBar().setValue(want)

    def _pad_bottom(self, extra: int) -> None:
        margins = self.body.contentsMargins()
        if margins.bottom() == PAGE_PAD_V + extra:
            return
        margins.setBottom(PAGE_PAD_V + extra)
        self.body.setContentsMargins(margins)
        if self.scroll_area is not None:                # 马上排版，滚动条的范围才跟得上
            inner = self.scroll_area.widget()
            assert inner is not None
            self.body.activate()
            QApplication.sendEvent(inner, QEvent(QEvent.Type.LayoutRequest))
            inner.resize(inner.width(), max(self.scroll_area.viewport().height(),
                                            self.body.sizeHint().height()))

    def hideEvent(self, event) -> None:
        if self.scroll_area is not None:
            self._pad_bottom(0)
        super().hideEvent(event)


class PlaceholderPage(Page):
    """还没搬过来的页面：虚线框里写一句说明。迁移完成后不再使用。"""

    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        box = QFrame(self)
        box.setProperty("role", "dashed")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(24, 40, 24, 40)
        label = QLabel(tr(spec.label), box)
        label.setProperty("role", "placeholder")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(label)
        self.body.addWidget(box)
        self.body.addStretch(1)


def build_page(ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> Page:
    """按键建页面。还没搬过来的页先用占位页。"""
    if spec.key == "home":
        from .home import HomePage

        return HomePage(ctx, spec, parent)
    if spec.key == "history":
        from .history import HistoryPage

        return HistoryPage(ctx, spec, parent)
    if spec.key == "stats":
        from .stats import StatsPage

        return StatsPage(ctx, spec, parent)
    if spec.key == "log":
        from .log import LogPage

        return LogPage(ctx, spec, parent)
    if spec.key == "translate":
        from .translate import TranslatePage

        return TranslatePage(ctx, spec, parent)
    if spec.key == "asr":
        from .asr import AsrPage

        return AsrPage(ctx, spec, parent)
    if spec.key == "speaker":
        from .speaker import SpeakerPage

        return SpeakerPage(ctx, spec, parent)
    if spec.key == "plugins":
        from .plugins import PluginsPage

        return PluginsPage(ctx, spec, parent)
    if spec.key == "interpret":
        from .interpret import InterpretPage

        return InterpretPage(ctx, spec, parent)
    if spec.key == "hotwords":
        from .hotwords import HotwordsPage

        return HotwordsPage(ctx, spec, parent)
    if spec.key == "ocr":
        from .ocr import OcrPage

        return OcrPage(ctx, spec, parent)
    if spec.key == "about":
        from .about import AboutPage

        return AboutPage(ctx, spec, parent)
    if spec.key == "pet":
        from .pet import PetPage

        return PetPage(ctx, spec, parent)
    if spec.key == "sounds":
        from .sounds import SoundsPage

        return SoundsPage(ctx, spec, parent)
    if spec.key == "vr":
        from .vr import VrPage

        return VrPage(ctx, spec, parent)
    if spec.key == "board":
        from .board import BoardPage

        return BoardPage(ctx, spec, parent)
    if spec.key == "annotate":
        from .annotate import AnnotatePage

        return AnnotatePage(ctx, spec, parent)
    if spec.key == "output":
        from .output import OutputPage

        return OutputPage(ctx, spec, parent)
    return PlaceholderPage(ctx, spec, parent)
