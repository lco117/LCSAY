"""日志页：lcsay.log 的尾巴。切到本页时读一次，可见期间每秒看一次文件戳（没变就不动）。

"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QTextCursor, QTextOption
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QToolButton, QWidget

from ...i18n import tr
from ...paths import logs_dir
from ...ui_common import LOG_TAIL_LINES
from .. import icons
from ..context import AppContext
from ..theme import Tokens
from . import Page, PageSpec

LOG_POLL_MS = 1000


def log_file() -> Path:
    return logs_dir() / "lcsay.log"


class LogPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, scrollable=False, parent=parent)
        self._stamp: tuple[int, int] | None = None
        head = QHBoxLayout()
        head.setSpacing(6)
        self.hint = QLabel("", self)
        self.hint.setProperty("role", "dim")
        head.addWidget(self.hint, 1)
        open_btn = QPushButton(tr("打开日志"), self)
        open_btn.clicked.connect(lambda: ctx.open_path(log_file()))
        head.addWidget(open_btn)
        # 刷新 / 打开文件夹做成图标按钮：一天点不了几次，含义靠悬停提示补足
        self.folder_btn = QToolButton(self)
        self.folder_btn.setToolTip(tr("所在文件夹"))
        self.folder_btn.clicked.connect(lambda: ctx.open_path(logs_dir()))
        self.refresh_btn = QToolButton(self)
        self.refresh_btn.setToolTip(tr("刷新"))
        self.refresh_btn.clicked.connect(lambda: self.refresh(force=True))
        for button in (self.folder_btn, self.refresh_btn):
            button.setAutoRaise(True)
            button.setFixedSize(30, 30)
            head.addWidget(button)
        self.body.addLayout(head)

        self.text = QPlainTextEdit(self)
        self.text.setReadOnly(True)
        # 按页面宽度自动折行，不要横向滚动条；长路径、网址这种没空格的一整串也能断开
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.text.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.text.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.text.setProperty("role", "log")
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPixelSize(13)
        self.text.setFont(mono)
        self.body.addWidget(self.text, 1)
        self._follow = True                     # 停在最底下，跟着新的走；自己往上翻就停住
        self._filling = False
        bar = self.text.verticalScrollBar()
        bar.valueChanged.connect(self._on_scroll)
        bar.rangeChanged.connect(lambda _low, _high: self._to_end())    # 换了窗口大小

        self.timer = QTimer(self)
        self.timer.setInterval(LOG_POLL_MS)
        self.timer.timeout.connect(self.refresh)
        ctx.theme_changed.connect(self._on_theme)
        self._on_theme(ctx.tokens)

    def _on_theme(self, tokens: Tokens) -> None:
        self.folder_btn.setIcon(icons.icon("folder", tokens.dim, 16))
        self.refresh_btn.setIcon(icons.icon("refresh", tokens.dim, 16))

    def refresh(self, force: bool = False) -> None:
        """只在文件变了才重画（mtime+size 做戳）；手动点刷新用 force=True。"""
        path = log_file()
        try:
            stat = path.stat()
        except OSError:
            stat = None
        stamp = (stat.st_mtime_ns, stat.st_size) if stat is not None else None
        if not force and stamp is not None and stamp == self._stamp:
            return
        if not force and self._reading():       # 正往上翻着看、或者选着字要复制：别把人拽回底下
            self.hint.setText(tr("有新的日志，拉到最底下继续"))
            return
        self._stamp = stamp
        if stat is None:
            body = (tr("还没有日志文件：{path}", path=path) + "\n"
                    + tr("（第一次写盘时创建；打包成窗口程序后日志也在这里）"))
            hint = tr("日志文件：{path}（尚未创建）", path=path)
        else:
            try:
                raw = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                raw = tr("读取失败：{err}", err=exc)
            lines = raw.splitlines()
            body = "\n".join(lines[-LOG_TAIL_LINES:])
            hint = tr("{path} · 共 {n} 行 · 切到本页时自动刷新", path=path, n=len(lines))
        self._filling = True
        self.text.setPlainText(body)
        self.text.moveCursor(QTextCursor.MoveOperation.End)
        self._filling = False
        self._follow = True
        self._to_end()
        self.hint.setText(hint)

    def _reading(self) -> bool:
        return self.text.textCursor().hasSelection() or not self._follow

    def _on_scroll(self, value: int) -> None:
        if not self._filling:
            self._follow = value >= self.text.verticalScrollBar().maximum() - 1

    def _to_end(self) -> None:
        if self._follow and not self._filling:
            bar = self.text.verticalScrollBar()
            bar.setValue(bar.maximum())

    def on_shown(self) -> None:
        self.refresh(force=True)
        self.timer.start()

    def hideEvent(self, event) -> None:
        self.timer.stop()
        super().hideEvent(event)
