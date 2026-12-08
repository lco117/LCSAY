"""打字说话的输入框：回车翻译并发出去，上下键翻之前打过的。"""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFocusEvent, QHideEvent, QKeyEvent
from PySide6.QtWidgets import QLineEdit, QWidget

from ...i18n import tr
from ..context import AppContext

log = logging.getLogger("ui.type")

KEEP = 30                    # 记住最近打过的多少句（只在内存里）
MAX_CHARS = 500


class TypeLine(QLineEdit):
    """`sent(文本)`：这一句交给引擎了。`dismissed()`：按了 Esc。"""

    sent = Signal(str)
    dismissed = Signal()

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._at = 0                           # 翻历史翻到第几条（0 = 正在打的这句）
        self._draft = ""
        self.setMaxLength(MAX_CHARS)
        self.setPlaceholderText(tr("打字说话：回车翻译并发送"))
        self.returnPressed.connect(self.submit)
        self.textEdited.connect(self._on_edited)

    def _on_edited(self, text: str) -> None:
        self._at = 0
        engine = self.ctx.engine
        if engine is not None:
            engine.set_typing(bool(text.strip()))     # 对方看得到「正在输入」

    def _stop_typing(self) -> None:
        """字还留在框里、人走开了：「正在输入」得灭。"""
        if self.text().strip() and self.ctx.engine is not None:
            self.ctx.engine.set_typing(False)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        self._stop_typing()
        super().focusOutEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self._stop_typing()
        super().hideEvent(event)

    def submit(self) -> bool:
        text = self.text().strip()
        if not text:
            return False
        engine = self.ctx.engine
        if engine is None:
            self.ctx.flash(tr("还没准备好，稍等一下"))
            return False
        try:
            engine.say_text(text)
        except Exception as exc:               # noqa: BLE001 - 打的字留在框里，别丢
            log.warning("打字发送失败：%s", exc)
            self.ctx.flash(tr("发送失败：{err}", err=str(exc)[:60]))
            return False
        history = self.ctx.typed
        if not history or history[-1] != text:
            history.append(text)
            del history[:-KEEP]
        self._at = 0
        self.clear()
        self.sent.emit(text)
        return True

    def recall(self, step: int) -> None:
        history = self.ctx.typed
        at = max(0, min(len(history), self._at + step))
        if at == self._at:
            return
        if self._at == 0:
            self._draft = self.text()
        self._at = at
        self.setText(self._draft if at == 0 else history[-at])

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key == Qt.Key.Key_Up:
            self.recall(1)
        elif key == Qt.Key.Key_Down:
            self.recall(-1)
        elif key == Qt.Key.Key_Escape:
            self._stop_typing()
            self.clear()
            self._at = 0
            self.dismissed.emit()
        else:
            super().keyPressEvent(event)
