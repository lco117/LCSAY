"""统计页的「做成图片」：选时间范围，看一眼预览，复制或存成 PNG。只在本机生成。"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from PySide6.QtCore import QSize, QStandardPaths, Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ... import recap
from ...i18n import tr
from ..context import AppContext
from ..recap_card import render
from ..widgets.controls import ToggleSwitch
from ..widgets.segment_row import SegmentRow

log = logging.getLogger("ui.recap")

PREVIEW = QSize(280, 470)
WIDTH = 700
SPANS = (("month", "这个月"), ("year", "今年"), ("all", "全部"))
#: (render 的参数名, 说明, 默认)。会露出别人名字的默认关
SWITCHES = (("worlds", "显示世界名", True), ("phrase", "显示我说得最多的一句", True),
            ("people", "显示常聊的人的名字", False))


class RecapPanel(QWidget):
    """弹窗里的内容：左边预览，右边选项和按钮。"""

    #: 后台算完了：(第几次算的, Recap 或 None)
    ready = Signal(int, object)

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.data: recap.Recap | None = None
        self.image: QImage | None = None
        self.span = "month"
        self._ticket = 0

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 4, 0, 0)
        row.setSpacing(22)
        self.preview = QLabel(self)
        self.preview.setFixedSize(PREVIEW)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setWordWrap(True)
        self.preview.setProperty("role", "hint")
        row.addWidget(self.preview)

        side = QVBoxLayout()
        side.setSpacing(12)
        row.addLayout(side, 1)
        self.spans = SegmentRow([(key, tr(label)) for key, label in SPANS], self)
        self.spans.select(self.span)
        self.spans.picked.connect(self.load)
        side.addWidget(self.spans)
        self.switches: dict[str, ToggleSwitch] = {}
        for key, label, on in SWITCHES:
            line = QHBoxLayout()
            text = QLabel(tr(label), self)
            text.setWordWrap(True)
            switch = ToggleSwitch(parent=self)
            switch.setChecked(on)
            switch.setAccessibleName(tr(label))
            switch.toggled.connect(lambda _on: self.redraw())
            line.addWidget(text, 1)
            line.addWidget(switch)
            side.addLayout(line)
            self.switches[key] = switch
        note = QLabel(tr("只在本机生成，不会上传。发给别人之前，先看看图上有没有不想公开的内容。"),
                      self)
        note.setProperty("role", "hint")
        note.setWordWrap(True)
        side.addWidget(note)
        side.addStretch(1)
        self.save_button = QPushButton(tr("保存图片"), self)
        self.save_button.setProperty("kind", "primary")
        self.save_button.clicked.connect(self.save)
        self.copy_button = QPushButton(tr("复制图片"), self)
        self.copy_button.clicked.connect(self.copy)
        for button in (self.save_button, self.copy_button):
            side.addWidget(button)

        self.ready.connect(self._show)
        self.load(self.span)

    # ---------- 数据 ----------
    def load(self, span: str) -> None:
        self.span = span
        self._ticket += 1
        ticket = self._ticket
        self._blank(tr("正在统计…"))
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
            self._blank(tr("这段时间没有聊天记录。开着「会话历史」说过的话才会算进来。"))
            return
        self.redraw()

    def _blank(self, text: str) -> None:
        self.image = None
        self.preview.setPixmap(QPixmap())
        self.preview.setText(text)
        self.save_button.setEnabled(False)
        self.copy_button.setEnabled(False)

    # ---------- 图 ----------
    def redraw(self) -> None:
        if self.data is None or self.data.empty:
            return
        self.image = render(self.data, self.ctx.tokens,
                            **{key: switch.isChecked() for key, switch in self.switches.items()})
        ratio = self.preview.devicePixelRatioF()
        small = QPixmap.fromImage(self.image.scaled(
            PREVIEW * ratio, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))
        small.setDevicePixelRatio(ratio)
        self.preview.setPixmap(small)
        self.save_button.setEnabled(True)
        self.copy_button.setEnabled(True)

    def copy(self) -> None:
        if self.image is not None:
            QApplication.clipboard().setImage(self.image)
            self.ctx.flash(tr("图片已复制，可以直接粘贴"))

    def file_name(self) -> str:
        last = self.data.last if self.data is not None else ""
        part = {"month": last[:7], "year": last[:4]}.get(self.span, "all")
        return f"LCSAY-{part}.png"

    def save(self) -> None:
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        path, _ = QFileDialog.getSaveFileName(
            self, tr("保存图片"), str(Path(folder) / self.file_name()), "PNG (*.png)")
        if path:
            self.write(path)

    def write(self, path: str) -> bool:
        if self.image is None:
            return False
        if not path.lower().endswith(".png"):
            path += ".png"
        done = self.image.save(path)
        self.ctx.flash(tr("已保存：{path}", path=path) if done
                       else tr("保存失败：{err}", err=path))
        return done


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
