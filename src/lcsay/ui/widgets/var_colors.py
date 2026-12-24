"""`{变量}` 像代码那样上色：气泡看板的行和「翻译气泡里发什么」的输入框共用一套。

按种类分色：译文、原话、读音、其它（时间、歌名这类看板变量）。不认识的不上色，拼错了一眼看得出来。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator

from PySide6.QtCore import QEvent, QObject, QRect
from PySide6.QtGui import QColor, QPainter, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QWidget

from ... import board, chunking
from ..text_units import to_index, to_units
from ..theme import current_tokens

_TOKEN = re.compile(r"\{([a-z_0-9]+)(?::[^{}]*)?\}")
#: 种类 -> (深色底上的颜色, 浅色底上的颜色)
COLORS = {
    "translation": ("#52adff", "#0b66c3"),
    "original": ("#4fe08f", "#137a4c"),
    "reading": ("#ffb938", "#9a5b00"),
    "other": ("#bf7fff", "#7a3fc2"),
}


def kind_of(name: str, extra: frozenset[str] = frozenset()) -> str:
    """这个变量算哪一类；不认识返回空串。"""
    if name in chunking.TRANSLATED:
        return "translation"
    if name == "original":
        return "original"
    if name in chunking.HOLES:
        return "reading"
    return "other" if name in board.KEYS or name == "line" or name in extra else ""


def dark_theme() -> bool:
    return QColor(current_tokens().text).lightness() > 128


def color_of(kind: str) -> QColor:
    return QColor(COLORS[kind][0 if dark_theme() else 1])


def spans(text: str, extra: frozenset[str] = frozenset()) -> Iterator[tuple[int, int, str]]:
    for found in _TOKEN.finditer(text):
        kind = kind_of(found[1], extra)
        if kind:
            yield found.start(), found.end(), kind


class VariableHighlighter(QSyntaxHighlighter):
    """多行输入框用。换主题时重新上一遍色。"""

    def __init__(self, editor: QPlainTextEdit) -> None:
        super().__init__(editor.document())
        self._dark = dark_theme()
        editor.installEventFilter(self)

    def highlightBlock(self, text: str) -> None:
        for start, end, kind in spans(text):
            style = QTextCharFormat()
            style.setForeground(color_of(kind))
            left = to_units(text, start)
            self.setFormat(left, to_units(text, end) - left, style)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.StyleChange and dark_theme() != self._dark:
            self._dark = dark_theme()
            self.rehighlight()
        return False


class VariableLineEdit(QLineEdit):
    """单行输入框：QLineEdit 不能分段设颜色，画完字再把变量那几段染上。"""

    def __init__(self, text: str, parent: QWidget | None = None,
                 extra: Callable[[], frozenset[str]] = frozenset) -> None:
        super().__init__(text, parent)
        self._extra = extra

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        text = self.displayText()
        found = list(spans(text, self._extra()))
        if not found:
            return
        metrics = self.fontMetrics()
        caret = self.cursorRect()
        before = text[:to_index(text, self.cursorPosition())]
        origin = caret.center().x() - metrics.horizontalAdvance(before)
        painter = QPainter(self)
        painter.setClipRect(self.rect().adjusted(8, 3, -8, -3))
        # 深色主题：取暗者，浅色的字被染色、深色的底不变；浅色主题反过来
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Darken if dark_theme()
                                   else QPainter.CompositionMode.CompositionMode_Lighten)
        for start, end, kind in found:
            left = origin + metrics.horizontalAdvance(text[:start])
            width = metrics.horizontalAdvance(text[start:end])
            painter.fillRect(QRect(left, 0, width, self.height()), color_of(kind))
        painter.end()
