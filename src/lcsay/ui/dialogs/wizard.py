"""首次设置向导：一步一页，把最容易走错的地方串一遍，全部画在主窗口里。

形态是一张浮在主窗口上的卡片（不铺遮罩、不是模态）：每一步都真的把页签切过去、
用红框把目标控件圈出来，底下的界面照常能点 —— 用户看到的是「这一步就在讲这一行」。
卡片永远钉在底部中央：位置、宽度、按钮都不动（带截图的那一步只是向上长高）。
要让开卡片的是页面：向导开着时给当前页垫一段底部留白，再把目标控件滚到卡片上方。

不走 `OverlayHost`：那一层会吃掉点击。向导卡片垫在它下面，对话框弹出来时自然盖住向导，
关掉后向导还在原处。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ..context import AppContext
from ..main_window import MainWindow
from ..pages import Page, page_index
from ..theme import current_tokens
from ..widgets.controls import Combo
from .osc_guide import BODY_PARTS, STEPS, step_column

log = logging.getLogger("ui.wizard")

CARD_WIDTH = 940
#: 圈住目标控件的方框：离控件多远、线多粗
RING_PAD = 5
RING_THICK = 2
#: 卡片离窗口底边多远
BOTTOM_GAP = 34
#: 卡片内容左右边距
CARD_PAD = 26
#: 红框跟随目标控件的间隔（用户滚动、切页、拉窗口时红框跟着走）
FOLLOW_MS = 60
#: 切页签后等布局落定再定位
SETTLE_MS = 30

Anchor = Callable[[Page], Sequence[QWidget]]


@dataclass(frozen=True)
class WizardStep:
    title: str
    body: tuple[str, ...]          # msgid 片段：逐段翻译再拼，换语言时才对得上
    page: str                      # 页面内部键
    anchor: Anchor                 # 从那一页上取要圈住的控件（一个或一整块）
    images: bool = False           # OSC 那一步配三张实机截图
    source: bool = False           # 按钮行里带「从哪里认识的」


#: 「从哪里认识的」选项：(代号, 显示名, 只在中文/非中文界面出现；None = 都出现)
SOURCES: list[tuple[str, str, bool | None]] = [
    ("", "不告诉你", None), ("bilibili", "哔哩哔哩", True), ("xiaohongshu", "小红书", True),
    ("douyin", "抖音", True), ("youtube", "YouTube", False), ("reddit", "Reddit", False),
    ("x", "X", False), ("tiktok", "TikTok", False), ("vrchat", "VRChat 里", None),
    ("github", "GitHub", None), ("friend", "朋友推荐", None), ("other", "其它", None),
]


def source_options(ui_lang: str) -> list[tuple[str, str]]:
    zh = ui_lang == "zh"
    return [(code, tr(label)) for code, label, only in SOURCES if only is None or only == zh]


def _one(name: str) -> Anchor:
    return lambda page: [getattr(page, name)]


def build_steps() -> list[WizardStep]:
    return [
        WizardStep("① 选择界面语言",
                   ("在下拉框里选你的语言，整份界面会立刻跟着变。之后在「关于」页随时能改。",),
                   "about", _one("lang_combo"), source=True),
        WizardStep("② 打开 VRChat 的 OSC", BODY_PARTS, "output", _one("osc_guide_btn"),
                   images=True),
        WizardStep("③ 选择麦克风",
                   ("对着麦克风说一句话，上面的电平条会跟着动 —— 动了就说明选对了。列表里没有你要的麦克风，就先换上面的「驱动」，再点右边的刷新按钮。",),  # noqa: E501
                   "asr", _one("device_combo")),
        WizardStep("④ 选择说话方式",
                   ("按一下热键说一句（默认），或者开「常开连续监听」让程序自己断句。在 VR 里手都在控制器上、眼睛还被头显挡着，推荐常开连续监听；识别后端会自动测一次显卡和 CPU，标出推荐的那个。",),  # noqa: E501
                   "asr", lambda page: [page.form.widgets["mode"]]),  # type: ignore[attr-defined]
        WizardStep("⑤ 静音联动（可选）",
                   ("打开这一项后，在游戏里解除静音就开始说话、静音就结束，不用再记热键。需要上一步的 VRChat OSC 开着；用不上就点跳过。",),  # noqa: E501
                   "output", _one("mute_switch")),
        WizardStep("⑥ 选择目标语言",
                   ("左边是你说的话的语言，右边是要翻成的语言。选完点「完成」，之后在这一页随时能改。",),
                   "translate", _one("target_combo")),
        WizardStep("⑦ 看看用了多少",
                   ("统计页只记数字、不记文本：说了多少句、多少字、平均识别与翻译耗时、最近 14 天的用量和目标语言分布。全部存在本地数据目录的 stats.json 里，随时能删掉重来。",),  # noqa: E501
                   "stats", lambda page: page.wizard_anchors),  # type: ignore[attr-defined]
        WizardStep("⑧ 调一调底部悬浮条",
                   ("输出页最下面是底部悬浮条：关掉「显示底部悬浮条」就完全不占屏幕；尺寸分小 / 中 / 大三档，主题可以跟随主界面也可以单独指定，透明度和离底距离也在这一组里。改完立刻生效，不用重启。",),  # noqa: E501
                   "output", _one("overlay_card")),
        WizardStep("⑨ 换个顺手的键",
                   ("热键就是那个开关：按一次开始说话，再按一次结束；常开监听时就是开始 / 停止监听。点「录制」，按下想要的组合就改好了 —— 被别的程序占着时，下面这一行会直接写清被谁占用。",),  # noqa: E501
                   "about", _one("hotkey_card")),
        WizardStep("⑩ 听懂扬声器里的声音（可选）",
                   ("想让程序听懂电脑里正在放的声音——游戏对白、别人在语音里说的话——就打开这一项。识别结果只显示在屏幕左上角那个固定窗口里，不会贴进 VRChat 气泡；它跟随系统默认播放设备，不需要装虚拟声卡；热键默认 shift+alt+r，和麦克风那个互不影响，可以同时开。这条通道不做边说边改的实时字幕，只显示整句定稿。用不上就点跳过。",),  # noqa: E501
                   "asr", _one("speaker_card")),
        WizardStep("⑪ 读屏幕上的字（可选）",
                   ("外语界面、菜单、说明看不清时，把这里打开（默认是关的），然后按 shift+alt+g 框一块屏幕区域：拖出矩形松手，程序就把这一块读出来再翻成你的语言。识别是一次性的——框一次识别一次，不会一直盯着屏幕，也不记住上次框在哪里。首次使用要先下载检测与识别两个模型（约 30 MB）。用不上就点跳过。",),  # noqa: E501
                   "ocr", _one("enable_switch")),
    ]


class _Ring(QWidget):
    """圈住目标控件的红框：只画边，鼠标事件全部放过去。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(current_tokens().danger), RING_THICK)
        painter.setPen(pen)
        half = RING_THICK / 2
        painter.drawRoundedRect(self.rect().toRectF().adjusted(half, half, -half, -half), 8, 8)


class Wizard(QObject):
    """`finished(bool skipped)`：向导关掉了。"""

    finished = Signal(bool)

    def __init__(self, ctx: AppContext, window: MainWindow,
                 steps: list[WizardStep] | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.window = window
        self.steps = steps if steps is not None else build_steps()
        self.index = 0
        self.card: QFrame | None = None
        self.ring: _Ring | None = None
        self._padded: tuple[Page, int] | None = None    # 垫了留白的页和它原来的下边距
        self._area_size: QSize | None = None
        self._closed = False
        self._source = ""                       # 翻页、换语言重画时保留已选项
        self._escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), window)
        self._escape.activated.connect(self._on_escape)
        self._follow = QTimer(self)
        self._follow.setInterval(FOLLOW_MS)
        self._follow.timeout.connect(self._tick)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(SETTLE_MS)
        self._settle.timeout.connect(self.reposition)
        ctx.rebuild_requested.connect(self._on_rebuild)

    # ---------- 对外 ----------
    @property
    def active(self) -> bool:
        return not self._closed and self.card is not None

    def render(self) -> None:
        """（重）画当前这一步。换界面语言之后再调一次。"""
        if self._closed or not self.steps:
            return
        step = self.steps[self.index]
        self._goto(step)
        self._drop_card()
        area = self.window.body_area
        if self.ring is None:
            self.ring = _Ring(area)
        self.card = self._build_card(step, area)
        self.card.show()
        self.reposition()
        self._settle.start()                    # 刚切页签：布局落定后再定一次位
        self._follow.start()

    def close(self, skipped: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        self._follow.stop()
        self._settle.stop()
        try:
            self.ctx.rebuild_requested.disconnect(self._on_rebuild)
        except (RuntimeError, TypeError):
            pass
        self._drop_card()
        self._unpad()
        if self.ring is not None:
            self.ring.hide()
            self.ring.deleteLater()
            self.ring = None
        self._escape.setEnabled(False)
        self._escape.deleteLater()
        self._event("guide_closed" if skipped else "guide_finished", step=str(self.index + 1))
        self.finished.emit(bool(skipped))

    def advance(self, delta: int) -> None:
        target = self.index + delta
        if target < 0:
            return
        if target >= len(self.steps):
            self.close(skipped=False)
            return
        self.index = target
        self._event("guide_step", step=str(target + 1))
        self.render()

    # ---------- 使用统计 ----------
    def _event(self, kind: str, **fields: object) -> None:
        if self.ctx.telemetry is not None:
            self.ctx.telemetry.event(kind, **fields)

    def _source_row(self, card: QFrame, height: int) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        question = QLabel(tr("你是从哪里认识 LCSAY 的？"), card)
        combo = Combo(card)
        for code, label in source_options(self.ctx.settings.ui_lang):
            combo.addItem(label, code)
        combo.setCurrentIndex(max(0, combo.findData(self._source)))
        combo.currentIndexChanged.connect(lambda _i: self._pick(str(combo.currentData() or "")))
        for widget in (question, combo):
            widget.setMaximumHeight(height)
            row.addWidget(widget)
        self.source_combo = combo
        return row

    def _pick(self, code: str) -> None:
        self._source = code
        if self.ctx.telemetry is not None:
            self.ctx.telemetry.set_source(code)

    # ---------- 内容 ----------
    @staticmethod
    def _body_text(step: WizardStep) -> str:
        return " ".join(tr(part) for part in step.body if part)

    def _card_width(self) -> int:
        return max(320, min(CARD_WIDTH, self.window.body_area.width() - 40))

    def _drop_card(self) -> None:
        card, self.card = self.card, None
        if card is not None:
            card.hide()
            card.deleteLater()

    def _build_card(self, step: WizardStep, area: QWidget) -> QFrame:
        card = QFrame(area)
        card.setProperty("role", "dialog")
        column = QVBoxLayout(card)
        column.setContentsMargins(CARD_PAD, 18, CARD_PAD, 18)
        column.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        kicker = QLabel(tr("首次设置"), card)
        kicker.setProperty("role", "kicker")
        count = QLabel(tr("第 {n} / {total} 步", n=self.index + 1, total=len(self.steps)), card)
        count.setProperty("role", "hint")
        cross = QPushButton("×", card)
        cross.setProperty("kind", "ghost")
        cross.setFixedWidth(32)
        cross.clicked.connect(lambda: self.close(skipped=True))
        head.addWidget(kicker)
        head.addWidget(count)
        head.addStretch(1)
        head.addWidget(cross)
        column.addLayout(head)

        title = QLabel(tr(step.title), card)
        title.setProperty("role", "h2")
        column.addWidget(title)
        body = QLabel(self._body_text(step), card)
        body.setProperty("role", "hint")
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        if not step.images:
            # 各步说明长短不一：都按最长的那段留高，翻步时卡片上沿也不动
            body.ensurePolished()
            box = QRect(0, 0, self._card_width() - 2 * CARD_PAD - 2, 10000)
            flags = int(Qt.TextFlag.TextWordWrap)
            body.setMinimumHeight(max(
                body.fontMetrics().boundingRect(box, flags, self._body_text(other)).height()
                for other in self.steps if not other.images))
        column.addWidget(body)

        if step.images:
            grid = QGridLayout()
            grid.setHorizontalSpacing(20)
            grid.setContentsMargins(0, 6, 0, 0)
            for index, (name, number, caption) in enumerate(STEPS):
                grid.addWidget(step_column(card, name, number, caption, size=220), 0, index)
            column.addLayout(grid)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 6, 0, 0)
        skip = QPushButton(tr("跳过向导"), card)
        skip.setProperty("kind", "ghost")
        skip.clicked.connect(lambda: self.close(skipped=True))
        back = QPushButton(tr("上一步"), card)
        back.clicked.connect(lambda: self.advance(-1))
        last = self.index >= len(self.steps) - 1
        forward = QPushButton(tr("完成") if last else tr("下一步"), card)
        forward.setProperty("kind", "primary")
        forward.setMinimumWidth(112)
        forward.clicked.connect(lambda: self.advance(1))
        buttons.addWidget(skip)
        if step.source:                         # 放在按钮行里：卡片高度和别的步一样
            skip.ensurePolished()
            buttons.addLayout(self._source_row(card, skip.sizeHint().height()))
        buttons.addStretch(1)
        buttons.addWidget(back)
        buttons.addWidget(forward)
        column.addLayout(buttons)
        self.back_button, self.next_button, self.skip_button = back, forward, skip
        return card

    # ---------- 定位 ----------
    def _page(self, step: WizardStep) -> Page:
        return self.window.pages[page_index(step.page)]

    def _goto(self, step: WizardStep) -> None:
        index = page_index(step.page)
        if index >= 0:
            self.window.show_page(index)

    def _targets(self) -> list[QWidget]:
        step = self.steps[self.index]
        try:
            widgets = list(step.anchor(self._page(step)))
        except Exception as exc:                # noqa: BLE001
            log.info("向导找不到目标控件：%s", exc)
            return []
        return [w for w in widgets if w is not None and shiboken6.isValid(w) and w.isVisible()]

    def _card_height(self, width: int) -> int:
        assert self.card is not None
        layout = self.card.layout()
        assert layout is not None
        layout.activate()
        if layout.hasHeightForWidth():
            return layout.totalHeightForWidth(width)
        return self.card.sizeHint().height()

    def _put_card(self) -> None:
        """钉在底部中央。"""
        assert self.card is not None
        area = self.window.body_area
        width = self._card_width()
        height = min(self._card_height(width), area.height() - 16)
        y = max(8, area.height() - BOTTOM_GAP - height)
        self.card.setGeometry((area.width() - width) // 2, y, width, height)

    def _unpad(self) -> None:
        padded, self._padded = self._padded, None
        if padded is None or not shiboken6.isValid(padded[0]):
            return
        page, bottom = padded
        margins = page.body.contentsMargins()
        margins.setBottom(bottom)
        page.body.setContentsMargins(margins)

    def _pad(self) -> None:
        """给当前页垫一段底部留白：靠近页尾的控件也能滚到卡片上方。"""
        assert self.card is not None
        page = self._page(self.steps[self.index])
        if self._padded is None or self._padded[0] is not page:
            self._unpad()
            if page.scroll_area is None:
                return
            self._padded = (page, page.body.contentsMargins().bottom())
        margins = page.body.contentsMargins()
        margins.setBottom(self._padded[1] + self.card.height() + BOTTOM_GAP)
        page.body.setContentsMargins(margins)
        # 滚动范围要等布局请求处理完才会更新
        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest.value)

    def reveal(self) -> None:
        """把目标控件（一个，或者一整块）滚到卡片上方看得见的位置。"""
        if self.card is None:
            return
        scroll = self._page(self.steps[self.index]).scroll_area
        widgets = self._targets()
        if scroll is None or not widgets:
            return
        view = scroll.viewport()
        tops = [w.mapTo(view, QPoint(0, 0)).y() for w in widgets]
        top = min(tops)
        bottom = max(y + w.height() for y, w in zip(tops, widgets, strict=True))
        card_top = self.card.y() - view.mapTo(self.window.body_area, QPoint(0, 0)).y()
        room_top = RING_PAD + 3
        room_bottom = max(room_top + 1, min(view.height(), card_top) - RING_PAD - 3)
        if top >= room_top and bottom <= room_bottom:
            return                              # 已经完整在视野里，页面别动
        bar = scroll.verticalScrollBar()
        if bottom - top <= room_bottom - room_top:
            want = bottom + bar.value() - room_bottom
        else:
            want = top + bar.value() - room_top     # 比可用区还高：贴上沿，尽量多露
        bar.setValue(int(want))

    def ring_box(self) -> QRect | None:
        """目标控件的并集（红框坐标，相对主体区域），到卡片上沿为止；看不见就是 None。"""
        widgets = self._targets()
        if not widgets:
            return None
        area = self.window.body_area
        box = QRect()
        for widget in widgets:
            box = box.united(QRect(widget.mapTo(area, QPoint(0, 0)), widget.size()))
        box = box.adjusted(-RING_PAD, -RING_PAD, RING_PAD, RING_PAD)
        scroll = self._page(self.steps[self.index]).scroll_area
        if scroll is not None:
            view = scroll.viewport()
            box = box.intersected(QRect(view.mapTo(area, QPoint(0, 0)), view.size()))
        if self.card is not None and box.bottom() >= self.card.y() and box.top() < self.card.y():
            box.setBottom(self.card.y() - 3)    # 目标比卡片上方还高：框收在卡片上沿
        return box if box.width() > 8 and box.height() > 8 else None

    def reposition(self) -> None:
        """卡片就位 → 页面垫留白、把目标滚到卡片上方 → 画红框。"""
        if not self.active or self.card is None:
            return
        self._area_size = self.window.body_area.size()
        self._put_card()
        self._pad()
        self.reveal()
        self._draw_ring()

    def _draw_ring(self) -> None:
        if self.ring is None or self.card is None:
            return
        box = self.ring_box()
        if box is None:
            self.ring.hide()
        else:
            if self.ring.geometry() != box:
                self.ring.setGeometry(box)
            if self.ring.isHidden():
                self.ring.show()
        self._restack()

    def _restack(self) -> None:
        """红框 < 卡片 < 对话框浮层。"""
        assert self.card is not None
        if self.ring is not None:
            self.ring.raise_()
        self.card.raise_()
        host = self.ctx.host
        if host is not None and host.active:
            host.raise_()

    def _tick(self) -> None:
        if not self.active:
            return
        if self.window.body_area.size() != self._area_size:
            self.reposition()
        else:
            self._draw_ring()

    # ---------- 事件 ----------
    def _on_escape(self) -> None:
        host = self.ctx.host
        if host is not None and host.active:
            host.press_escape()                 # 对话框开着：Esc 归它
            return
        self.close(skipped=True)

    def _on_rebuild(self) -> None:
        # 主窗口先重建页面（它连得更早），下一轮事件循环再重画这一步
        QTimer.singleShot(0, self, self.render)
