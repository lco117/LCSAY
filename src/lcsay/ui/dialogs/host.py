"""主窗口内的浮层：半透明遮罩 + 居中卡片（对话框、教程、向导共用）。

为什么不用 QDialog.exec()：模态对话框是独立窗口，会被游戏全屏、任务栏切换搅乱
（旧版界面就吃过「抓取留在看不见的窗口上，整个界面点不动」的亏）；
画在主窗口里的浮层永远跟着主窗口走，也不开嵌套事件循环 —— 结果一律走回调。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QColor, QKeyEvent, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ..theme import current_tokens

#: (按钮文案, 返回值, 样式 primary / danger / ghost / "")
Option = tuple[str, object, str]


class OverlayHost(QWidget):
    """盖满主窗口的浮层。同一时刻只放一张卡片；`show_card` 会先收掉上一张。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.hide()
        self._card: QFrame | None = None
        self._dim = True
        self._on_escape: Callable[[], None] | None = None
        self._on_enter: Callable[[], None] | None = None
        self._on_close: Callable[[], None] | None = None
        self._queue: list[Callable[[], None]] = []
        self._incoming: Callable[[], None] | None = None   # when_free 正在弹的那张
        self._requeue: Callable[[], None] | None = None    # 当前这张被顶掉时怎么重弹
        #: 摆卡片的那个函数。它多半是某个普通对象的方法，按钮连的也是那个对象：Qt 不留着它，
        #: 这里也不留的话，它一被回收，按钮还在、点了却没有反应
        self._build: Callable[[QFrame, QVBoxLayout], None] | None = None
        parent.installEventFilter(self)

    # ---------- 显示 / 关闭 ----------
    @property
    def active(self) -> bool:
        return self._card is not None

    @property
    def card(self) -> QFrame | None:
        return self._card

    def when_free(self, show: Callable[[], None]) -> None:
        """后台流程自己冒出来的对话框（更新、启动检查、密钥警告）走这里：

        浮层空着就立刻弹，否则排队等当前这张关掉 —— 直接顶掉的话，被顶掉那张的
        回调永远不会来（比如更新流程就卡在「下载中」）。弹出来之后又被别的卡片顶掉的，
        重新排队，等浮层空了再弹一次。
        """
        def run() -> None:
            self._incoming = run
            try:
                show()
            finally:
                self._incoming = None

        if self.active:
            self._queue.append(run)
        else:
            run()

    def _drain(self) -> None:
        if not self.active and self._queue:
            self._queue.pop(0)()

    def press_escape(self) -> None:
        if self._on_escape is not None:
            self._on_escape()

    def show_card(self, build: Callable[[QFrame, QVBoxLayout], None], width: int = 520,
                  dim: bool = True, escape: Callable[[], None] | None = None,
                  enter: Callable[[], None] | None = None,
                  on_close: Callable[[], None] | None = None) -> QFrame:
        displaced = self._requeue
        self._discard()
        if displaced is not None:
            self._queue.insert(0, displaced)
        card = QFrame(self)
        card.setProperty("role", "dialog")
        card.setFixedWidth(width)
        column = QVBoxLayout(card)
        column.setContentsMargins(26, 22, 26, 20)
        column.setSpacing(10)
        build(card, column)
        self._card, self._build = card, build
        self._requeue, self._incoming = self._incoming, None
        self._dim = dim
        self._on_escape, self._on_enter, self._on_close = escape, enter, on_close
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self.show()
        self.raise_()
        card.show()
        self._place_card()
        self.setFocus()
        return card

    def close_card(self, notify: bool = True) -> None:
        callback = self._on_close
        self._discard()
        self.hide()
        if notify and callback is not None:
            callback()
        if self._queue:                         # 等回调先跑完：它可能接着弹下一张
            QTimer.singleShot(0, self, self._drain)

    def _discard(self) -> None:
        card, self._card = self._card, None
        self._requeue = self._build = None
        self._on_escape = self._on_enter = self._on_close = None
        if card is not None:
            card.hide()
            card.deleteLater()

    def refit(self) -> None:
        """卡片里的字变多变少了（等到了回答）：重新量高度、摆正。"""
        QTimer.singleShot(0, self, self._place_card)

    def _place_card(self) -> None:
        card = self._card
        if card is None:
            return
        card.adjustSize()
        # 会换行的说明有多高要看卡片多宽，sizeHint 不知道宽度，多半估高了
        wanted = card.heightForWidth(card.width()) if card.hasHeightForWidth() \
            else card.sizeHint().height()
        height = min(wanted, max(120, self.height() - 60))
        card.resize(card.width(), height)
        card.move((self.width() - card.width()) // 2, max(30, (self.height() - height) // 2))

    # ---------- 事件 ----------
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
            parent = self.parentWidget()
            if parent is not None:
                self.setGeometry(parent.rect())
                self._place_card()
        return False

    def paintEvent(self, _event) -> None:
        if not self._dim:
            return
        painter = QPainter(self)
        color = QColor(0, 0, 0, 150 if current_tokens().is_dark else 80)
        painter.fillRect(self.rect(), color)
        painter.end()

    def mousePressEvent(self, event) -> None:
        event.accept()                          # 遮罩吃掉点击：底下的界面不响应

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape and self._on_escape is not None:
            self._on_escape()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._on_enter is not None:
            self._on_enter()
            return
        super().keyPressEvent(event)

    # ---------- 常用卡片 ----------
    def choice(self, title: str, message: str, options: Sequence[Option],
               on_done: Callable[[object], None] | None = None, width: int = 520,
               extra: Callable[[QFrame, QVBoxLayout], None] | None = None) -> None:
        """标题 + 正文 + 一排按钮。点哪个就把它的返回值交给 `on_done`；Esc = None。

        `title` / `message` / 按钮文案都传中文原文，这里统一 tr()。
        """
        settled = {"done": False}

        def finish(value: object) -> None:
            if settled["done"]:
                return
            settled["done"] = True
            self.close_card(notify=False)
            if on_done is not None:
                on_done(value)

        def build(card: QFrame, column: QVBoxLayout) -> None:
            head = QLabel(tr(title), card)
            head.setProperty("role", "h2")
            head.setWordWrap(True)
            column.addWidget(head)
            if message:
                body = QLabel(tr(message), card)
                body.setWordWrap(True)
                body.setProperty("role", "body")
                body.setTextFormat(Qt.TextFormat.PlainText)   # 正文可能带网络来的文字
                body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                column.addWidget(body)
            if extra is not None:
                extra(card, column)
            column.addSpacing(6)
            row = QHBoxLayout()
            row.addStretch(1)
            for label, value, kind in options:
                button = QPushButton(tr(label), card)
                if kind:
                    button.setProperty("kind", kind)
                button.clicked.connect(lambda _c=False, v=value: finish(v))
                row.addWidget(button)
            column.addLayout(row)

        primary = next((value for _l, value, kind in options if kind == "primary"), None)
        self.show_card(build, width=width, escape=lambda: finish(None),
                       enter=(lambda: finish(primary)) if primary is not None else None)
