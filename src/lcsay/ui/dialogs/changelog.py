"""「更新内容」：当前版本到新版本之间所有版本的说明，可滚动、可直接点「下载并安装」。

画在主窗口的浮层里。说明来自网络，一律用 `insertText` 当纯文本写进只读文本框：
没有 HTML 解释、没有可点的链接。
"""

from __future__ import annotations

import webbrowser
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QTextBlockFormat, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from ...i18n import tr
from ...release_notes import inline_segments, parse_blocks, version_arrow
from ...update import ReleaseNote
from ..theme import current_tokens
from .host import OverlayHost

CARD_WIDTH = 660
#: kind -> (字号 px, 加粗, 段前距, 左缩进)
_BLOCKS = {
    "h1": (16, True, 10, 0), "h2": (15, True, 10, 0), "h3": (13, True, 6, 0),
    "bullet": (13, False, 2, 14), "quote": (13, False, 2, 12), "table": (12, False, 0, 8),
    "code": (12, False, 0, 8), "para": (13, False, 2, 0),
}


class ChangelogCard:
    def __init__(self, host: OverlayHost, current: str, target_tag: str, web_url: str,
                 on_install: Callable[[], None] | None,
                 on_retry: Callable[[], None] | None = None,
                 install_text: str = "下载并安装",
                 on_skip: Callable[[], None] | None = None) -> None:
        self.host = host
        self.web_url = web_url
        self._on_install = on_install
        self._on_retry = on_retry
        self._on_skip = on_skip
        self.card: QFrame | None = None
        area = host.window()
        width = max(460, min(CARD_WIDTH, area.width() - 40))
        height = max(220, min(440, area.height() - 260))

        def build(card: QFrame, column: QVBoxLayout) -> None:
            self.card = card
            head = QHBoxLayout()
            head.setSpacing(12)
            title = QLabel(tr("更新内容"), card)
            title.setProperty("role", "h2")
            head.addWidget(title)
            pill = QLabel(version_arrow(current, target_tag), card)
            pill.setTextFormat(Qt.TextFormat.PlainText)
            pill.setProperty("role", "chip")
            pill.setContentsMargins(10, 2, 10, 2)
            head.addWidget(pill)
            head.addStretch(1)
            column.addLayout(head)

            self.text = QTextEdit(card)
            self.text.setReadOnly(True)
            self.text.setFixedHeight(height)
            column.addWidget(self.text)

            row = QHBoxLayout()
            self.install_button: QPushButton | None = None
            if on_install is not None:
                self.install_button = QPushButton(tr(install_text), card)
                self.install_button.setProperty("kind", "primary")
                self.install_button.clicked.connect(self._install)
                row.addWidget(self.install_button)
            if web_url:
                web = QPushButton(tr("在网页查看"), card)
                web.clicked.connect(self._open_web)
                row.addWidget(web)
            self.retry_button = QPushButton(tr("重试"), card)     # 平时不显示，加载失败才露出来
            self.retry_button.clicked.connect(self._retry)
            self.retry_button.hide()
            row.addWidget(self.retry_button)
            row.addStretch(1)
            if on_skip is not None:
                skip = QPushButton(tr("跳过此版本"), card)
                skip.setProperty("kind", "ghost")
                skip.clicked.connect(self._skip)
                row.addWidget(skip)
            close = QPushButton(tr("关闭"), card)
            close.setProperty("kind", "ghost")
            close.clicked.connect(self.close)
            row.addWidget(close)
            column.addLayout(row)

        host.show_card(build, width=width, escape=self.close)
        self.set_loading()

    def alive(self) -> bool:
        return self.card is not None and self.host.card is self.card

    def close(self) -> None:
        if self.alive():
            self.host.close_card()
        self.card = None

    # ---------- 内容 ----------
    def _write(self, cursor: QTextCursor, text: str, px: int = 13, bold: bool = False,
               color: str = "", mono: bool = False, background: str = "") -> None:
        fmt = QTextCharFormat()
        font = QFont(self.text.font())
        if mono:
            font.setFamilies(["Consolas", *font.families()])
        font.setPixelSize(px)
        font.setWeight(QFont.Weight.Medium if bold else QFont.Weight.Normal)
        fmt.setFont(font)
        fmt.setForeground(QColor(color or current_tokens().text))
        if background:
            fmt.setBackground(QColor(background))
        cursor.insertText(text, fmt)

    def _block(self, cursor: QTextCursor, top: int = 0, indent: int = 0) -> None:
        fmt = QTextBlockFormat()
        fmt.setTopMargin(top)
        fmt.setBottomMargin(2)
        fmt.setLeftMargin(indent)
        if cursor.document().isEmpty():
            cursor.setBlockFormat(fmt)
        else:
            cursor.insertBlock(fmt)

    def _message(self, text: str) -> None:
        self.text.clear()
        self._write(self.text.textCursor(), text, color=current_tokens().dim)

    def set_loading(self) -> None:
        self.retry_button.hide()
        self._message(tr("正在加载更新内容…"))

    def set_error(self, reason: str) -> None:
        """取更新说明失败：说清楚是「没取到」（而不是「没写说明」），并给重试。"""
        self._message(tr("更新内容加载失败：{reason}", reason=reason or tr("网络不可用")))
        self.retry_button.setVisible(self._on_retry is not None)

    def set_notes(self, notes: list[ReleaseNote]) -> None:
        self.retry_button.hide()
        if not notes:
            self._message(tr("这个版本没有填写更新说明。"))
            return
        self.text.clear()
        t = current_tokens()
        cursor = self.text.textCursor()
        for index, note in enumerate(notes):
            same = not note.name or note.name == note.tag
            self._block(cursor, top=16 if index else 0)
            self._write(cursor, note.tag if same else f"{note.tag}  {note.name}", 16, True,
                        t.accent)
            if note.date:
                self._write(cursor, f"   {note.date}", 12, color=t.dim)
            for kind, text in parse_blocks(note.body):
                if kind == "blank":
                    continue
                px, bold, top, indent = _BLOCKS.get(kind, _BLOCKS["para"])
                self._block(cursor, top, indent)
                color = t.dim if kind in ("quote", "table") else ""
                if kind in ("table", "code"):
                    self._write(cursor, text, px, color=color, mono=True,
                                background=t.alt if kind == "code" else "")
                    continue
                if kind == "bullet":
                    self._write(cursor, "•  ", px)
                for style, chunk in inline_segments(text):
                    self._write(cursor, chunk, px, bold or style == "bold", color,
                                mono=style == "code",
                                background=t.alt if style == "code" else "")
        self.text.moveCursor(QTextCursor.MoveOperation.Start)

    # ---------- 动作 ----------
    def _install(self) -> None:
        self.close()
        if self._on_install is not None:
            self._on_install()

    def _skip(self) -> None:
        self.close()
        if self._on_skip is not None:
            self._on_skip()

    def _retry(self) -> None:
        if self._on_retry is not None:
            self.set_loading()
            self._on_retry()

    def _open_web(self) -> None:
        try:
            webbrowser.open(self.web_url)
        except Exception:                       # noqa: BLE001
            pass
