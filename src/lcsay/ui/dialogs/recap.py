"""统计页的「做成图片」：选时间范围，看一眼预览，复制或存成 PNG。只在本机生成。"""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QSize, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ... import recap
from ...i18n import tr
from ..context import AppContext
from ..recap_card import render
from ..widgets.segment_row import SegmentRow
from .image_panel import ImagePanel

log = logging.getLogger("ui.recap")

PREVIEW = QSize(280, 470)
WIDTH = 700
SPANS = (("month", "这个月"), ("year", "今年"), ("all", "全部"))
#: (render 的参数名, 说明, 默认)。会露出别人名字的默认关
SWITCHES = (("worlds", "显示世界名", True), ("phrase", "显示我说得最多的一句", True),
            ("people", "显示常聊的人的名字", False))


class RecapPanel(ImagePanel):
    """弹窗里的内容：左边预览，右边选项和按钮。"""

    #: 后台算完了：(第几次算的, Recap 或 None)
    ready = Signal(int, object)

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent)
        self.data: recap.Recap | None = None
        self.span = "month"
        self._ticket = 0

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 4, 0, 0)
        row.setSpacing(22)
        self.preview.setFixedSize(PREVIEW)
        row.addWidget(self.preview)

        side = QVBoxLayout()
        side.setSpacing(12)
        row.addLayout(side, 1)
        self.spans = SegmentRow([(key, tr(label)) for key, label in SPANS], self)
        self.spans.select(self.span)
        self.spans.picked.connect(self.load)
        side.addWidget(self.spans)
        for key, label, on in SWITCHES:
            self.add_switch(side, key, label, on)
        self.add_foot(side)

        self.ready.connect(self._show)
        self.load(self.span)

    # ---------- 数据 ----------
    def load(self, span: str) -> None:
        self.span = span
        self._ticket += 1
        ticket = self._ticket
        self.blank(tr("正在统计…"))
        journal = getattr(self.ctx.engine, "journal", None)
        if journal is None:
            self._show(ticket, None)
            return

        def work() -> None:
            try:
                found = recap.collect(journal.store, span)
            except Exception as exc:            # noqa: BLE001 - 库坏了就当没有记录
                log.info("统计聊天回顾失败：%s", exc)
                found = None
            try:
                self.ready.emit(ticket, found)
            except RuntimeError:                # 弹窗已经关了
                pass

        threading.Thread(target=work, name="recap", daemon=True).start()

    def _show(self, ticket: int, data: recap.Recap | None) -> None:
        if ticket != self._ticket:              # 又换了范围，这份过时了
            return
        self.data = data
        if data is None or data.empty:
            self.blank(tr("这段时间没有聊天记录。开着「会话历史」说过的话才会算进来。"))
            return
        self.redraw()

    # ---------- 图 ----------
    def redraw(self) -> None:
        if self.data is None or self.data.empty:
            return
        self.put(render(self.data, self.ctx.tokens,
                        **{key: switch.isChecked() for key, switch in self.switches.items()}))

    def file_name(self) -> str:
        last = self.data.last if self.data is not None else ""
        part = {"month": last[:7], "year": last[:4]}.get(self.span, "all")
        return f"LCSAY-{part}.png"


def show_recap(ctx: AppContext) -> RecapPanel | None:
    host = ctx.host
    if host is None:
        return None
    made: list[RecapPanel] = []

    def build(card: QFrame, column: QVBoxLayout) -> None:
        head = QHBoxLayout()
        title = QLabel(tr("把聊天统计做成一张图"), card)
        title.setProperty("role", "h2")
        close = QPushButton(tr("关闭"), card)
        close.clicked.connect(lambda: host.close_card())
        head.addWidget(title, 1)
        head.addWidget(close)
        column.addLayout(head)
        made.append(RecapPanel(ctx, card))
        column.addWidget(made[0])

    host.show_card(build, width=WIDTH, escape=host.close_card)
    return made[0]
