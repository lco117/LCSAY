"""打字说话的输入框：回车翻译并发出去，上下键翻之前打过的。

`@` 挑房间里的人名、`/` 挑常用语，名单见 `suggest`；旁边的「不翻译」开着时写什么发什么。
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QFocusEvent, QHideEvent, QInputMethodEvent, QKeyEvent
from PySide6.QtWidgets import QLineEdit, QSizePolicy, QToolButton, QWidget

from ... import phrases
from ...i18n import tr
from .. import icons, phrase_menu
from ..context import AppContext
from . import suggest
from .finder import _warm_pinyin

log = logging.getLogger("ui.type")

KEEP = 30                    # 记住最近打过的多少句（只在内存里）
MAX_CHARS = 500
TYPING_MS = 2000             # 打字期间「正在输入」每隔这么久再报一次


class TypeLine(QLineEdit):
    """`sent(文本)`：这一句交给引擎了。`dismissed()`：按了 Esc。"""

    sent = Signal(str)
    dismissed = Signal()

    def __init__(self, ctx: AppContext, parent: QWidget | None = None,
                 suggest_above: bool = False) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._at = 0                           # 翻历史翻到第几条（0 = 正在打的这句）
        self._draft = ""
        self.setMaxLength(MAX_CHARS)
        self._above = suggest_above            # 名单往上弹（输入条在屏幕下方）
        self._popup: suggest.SuggestList | None = None
        self._token: suggest.Token | None = None
        self._found: list[str] = []
        self._refused = -1                     # 按 Esc 关掉的是哪个位置的触发符
        self._composing = False                # 输入法里正拼着字，还没上屏
        self._typing = QTimer(self)
        self._typing.setInterval(TYPING_MS)
        self._typing.timeout.connect(self._show_typing)
        self.setToolTip(tr("@ 挑房间里的人名 · / 挑常用语 · ↑↓ 翻之前打过的"))
        self._show_mode(ctx.type_raw)
        ctx.type_raw_changed.connect(self._show_mode)
        self.cursorPositionChanged.connect(lambda _old, _new: self._follow_cursor())
        self.returnPressed.connect(self.submit)
        self.textEdited.connect(self._on_edited)

    def _show_mode(self, raw: bool) -> None:
        self.setPlaceholderText(tr("打字说话：回车直接发，不翻译") if raw
                                else tr("打字说话：回车翻译并发送"))

    # ---------- 快捷输入 ----------
    def _names(self) -> list[str]:
        journal = getattr(self.ctx.engine, "journal", None)
        if journal is None or not self.ctx.settings.vrchat_roster_enabled:
            return []
        try:
            return list(journal.roster.room().players)
        except Exception as exc:               # noqa: BLE001 - 读不到名单不能挡着打字
            log.info("读房间名单失败：%s", exc)
            return []

    def suggesting(self) -> bool:
        return self._popup is not None and self._popup.isVisible()

    def _look(self) -> None:
        """按光标前面的字更新名单。"""
        token = suggest.token_at(self.text(), self.cursorPosition())
        if token is None:
            self._refused = -1
            self._close_list()
            return
        if token.start == self._refused:
            return
        if token.kind == suggest.NAME:
            source = self._names()
            empty = tr("还没读到房间里的人：VRChat 没在运行，或者房间名单没开。")
        else:
            source = phrases.clean(self.ctx.settings.phrases)
            empty = tr("还没有常用语，点右边的 ☆ 存几句。")
        if not token.query:
            _warm_pinyin(source)
        found = suggest.pick(source, token.query)
        tell = not source and not token.query  # 只单打一个 @ 或 / 时才说明为什么是空的
        if not found and not tell:
            self._close_list()
            return
        if self._token is None or token.start != self._token.start or found != self._found:
            if self._popup is None:
                self._popup = suggest.SuggestList(self)
                self._popup.picked.connect(self._take)
            self._popup.fill(found, "" if found else empty)
        self._token, self._found = token, found
        popup = self._popup
        if popup is not None:
            popup.place(self, max(0, self.cursorRect().left() - 12), self._above)
            popup.show()
            popup.raise_()

    def _follow_cursor(self) -> None:
        if self.suggesting():
            self._look()

    def _close_list(self) -> None:
        self._token, self._found = None, []
        if self._popup is not None:
            self._popup.hide()

    def _take(self, row: int) -> None:
        """把触发符和后面打的字换成选中的那条。"""
        token = self._token
        if token is None or not 0 <= row < len(self._found):
            return
        text, end = self._found[row], self.cursorPosition()
        self._close_list()
        self.setSelection(token.start, end - token.start)
        self.insert(text + " " if token.kind == suggest.NAME else text)

    def _list_key(self, event: QKeyEvent) -> bool:
        """名单开着时先归它管；返回 True = 这个键用掉了。"""
        popup, token = self._popup, self._token
        if popup is None or token is None or not self.suggesting():
            return False
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self._refused = token.start
            self._close_list()
            return True
        if not self._found:
            return False
        letter = event.text().casefold()
        plain = not event.modifiers() & (Qt.KeyboardModifier.ControlModifier
                                         | Qt.KeyboardModifier.AltModifier)
        # 还没打字筛选时 W S 也能上下移；打了字以后它们就是字母
        up = key == Qt.Key.Key_Up or (plain and not token.query and letter == "w")
        down = key == Qt.Key.Key_Down or (plain and not token.query and letter == "s")
        if up or down:
            popup.move_by(-1 if up else 1)
            return True
        if key not in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab):
            return False
        self._take(popup.list.currentRow())
        return True

    def event(self, event: QEvent) -> bool:
        # Tab 在 keyPressEvent 之前就会被拿去换焦点
        if (event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent)
                and event.key() == Qt.Key.Key_Tab and self._list_key(event)):
            return True
        return super().event(event)

    def _on_edited(self, text: str) -> None:
        self._at = 0
        self._look()
        self._show_typing()

    def inputMethodEvent(self, event: QInputMethodEvent) -> None:
        # 用输入法打中文、日文时，字上屏之前 textEdited 不会来
        self._composing = bool(event.preeditString())
        super().inputMethodEvent(event)
        self._show_typing()

    def _show_typing(self) -> None:
        """框里有字、或者正拼着字：对方看得到「正在输入」。"""
        on = self._composing or bool(self.text().strip())
        if on != self._typing.isActive():
            (self._typing.start if on else self._typing.stop)()
        elif not on:
            return
        if self.ctx.engine is not None:
            self.ctx.engine.set_typing(on)

    def _stop_typing(self) -> None:
        """字还留在框里、人走开了：「正在输入」得灭。"""
        self._composing = False
        if self._typing.isActive():
            self._typing.stop()
            if self.ctx.engine is not None:
                self.ctx.engine.set_typing(False)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        self._close_list()
        self._stop_typing()
        super().focusOutEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self._close_list()
        self._stop_typing()
        super().hideEvent(event)

    def submit(self) -> bool:
        text = self.text().strip()
        if not text:
            return False
        self._close_list()
        if not phrase_menu.say(self.ctx, text, self.ctx.type_raw):
            return False                       # 打的字留在框里，别丢
        history = self.ctx.typed
        if not history or history[-1] != text:
            history.append(text)
            del history[:-KEEP]
        self._at = 0
        self._typing.stop()                    # 提示留着，这句发出去才灭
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
        if self._list_key(event):
            return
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


class RawToggle(QToolButton):
    """「不翻译」开关：开着时变蓝，`wordy` 的还写出字来。首页和输入条上的那两个是同一个状态。"""

    def __init__(self, ctx: AppContext, parent: QWidget | None = None,
                 wordy: bool = False) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.wordy = wordy
        self.setObjectName("RawToggle")
        self.setCheckable(True)
        self.setIconSize(QSize(16, 16))
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setText(" " + tr("不翻译"))
        self.setAccessibleName(tr("不翻译"))
        self.clicked.connect(lambda on: ctx.set_type_raw(bool(on)))
        ctx.type_raw_changed.connect(self.show_state)
        ctx.theme_changed.connect(lambda _t: self.show_state(self.ctx.type_raw))
        self.show_state(ctx.type_raw)

    def show_state(self, on: bool) -> None:
        t = self.ctx.tokens
        self.setChecked(on)
        self.setIcon(icons.icon("translate_off" if on else "translate",
                                t.accent if on else t.dim, 16))
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon if on and self.wordy
                                else Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.setToolTip(tr("现在写什么发什么，不翻译。点一下恢复翻译") if on
                        else tr("现在会翻译。点一下改成写什么发什么"))
