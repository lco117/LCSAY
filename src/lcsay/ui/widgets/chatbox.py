"""首页中间那只仿 VRChat 的聊天气泡：边说边出字，发出去后显示对方看到的内容。

只管麦克风通道。样子是自己画的（深色半透明圆角框 + 小尾巴 + 居中白字），不用任何游戏素材；
两套主题里它都是深色的，和游戏里一致。气泡在控件里上下居中，附注和字数贴着气泡底边：
附注在尾巴左边，字数在尾巴右边。
鼠标指着能改的气泡时，描边换成主题色，附注的位置临时换成修改提示。

状态逻辑单独放在 `BubbleState`（不碰绘图，好单测），优先级：
正在说 > 等翻译 > 刚开麦还没出字 > 已发出的内容 > 空闲提示。
"""

from __future__ import annotations

import html
import time
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFocusEvent,
    QFont,
    QInputMethodEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QTextCursor,
    QTextDocument,
    QTextOption,
)
from PySide6.QtWidgets import QApplication, QFrame, QSizePolicy, QTextEdit, QWidget

from ...i18n import tr
from ..theme import current_tokens

#: VRChat 聊天框一条最多的字符数
CHATBOX_LIMIT = 144
#: 定稿后这么久还没等到译文，就不再显示三个点（那句多半被丢掉了）
PENDING_TIMEOUT_S = 15.0
HEIGHT = 114
MAX_BUBBLE_W = 540
MIN_BUBBLE_W = 96
TAIL_H, TAIL_W, RADIUS, PAD_X, PAD_Y = 9, 18, 14, 16, 9
FOOT_H = 14
FOOT_GAP = 3                   # 气泡底边到下面那行小字
FONT_SIZES = (18, 16, 15, 14, 13, 12, 11, 10, 9)
IDLE_FONT_MAX = 14             # 空闲提示不用正文那么大的字
BUBBLE_BG = QColor(36, 40, 48, 238)
BUBBLE_EDGE = QColor(255, 255, 255, 56)
TEXT = "#ffffff"
FADED = "#9aa3ad"
DOTS_MS = 130

IDLE, LISTENING, SPEAKING, WAITING, SENT = "idle", "listening", "speaking", "waiting", "sent"
EDITING = "editing"              # 正在气泡里改字
CARET_W = 3                      # 输入框比字宽一点，光标才露得出来
_BUSY = ("recording", "finalizing")


@dataclass(frozen=True)
class View:
    mode: str
    stable: str = ""
    tentative: str = ""
    note: str = ""
    pages: int = 1


@dataclass
class Layout:
    body: QRectF
    document: QTextDocument | None
    text_w: float
    text_h: float
    dot_h: float


class BubbleState:
    def __init__(self) -> None:
        self.reset()
        self.phase = ""

    def reset(self) -> None:
        self.live: tuple[str, str] | None = None
        self.draft = ""                                  # 正在说的这句的半句译文
        #: 此刻发给 VRChat 的那串字（逐字相同）；None = 引擎没报过，按原来的样子显示
        self.box: str | None = None
        self.pending: list[tuple[str, float]] = []       # (定稿原文, 定稿时刻)
        self.message: tuple[str, int, str] | None = None  # (内容, 页数, 附注)
        self.message_at = 0.0

    def caption(self, stable: str, tentative: str, final: bool,
                now: float | None = None) -> None:
        if final:
            self.live, self.draft, self.box = None, "", None
            if stable:
                self.pending.append((stable, time.monotonic() if now is None else now))
        else:
            self.live = (stable, tentative) if stable or tentative else None

    def sent(self, text: str, src: str = "", pages: int = 1, note: str = "",
             now: float | None = None) -> None:
        """一句发出去了（或确定发不出去了）：它和排在它前面的定稿都不用再等。"""
        for index, (waiting, _at) in enumerate(self.pending):
            if src and (src in waiting or waiting in src):
                del self.pending[:index + 1]
                break
        else:
            self.pending.clear()
        self.message = (text, max(1, pages), note)
        self.message_at = time.monotonic() if now is None else now

    def set_phase(self, phase: str, recording_s: float = 0.0,
                  now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self.pending = [p for p in self.pending if now - p[1] < PENDING_TIMEOUT_S]
        if phase == self.phase:
            return
        if phase == "recording" and self.message_at < now - recording_s - 0.5:
            self.message = None                   # 新的一段开始：上一段的内容收起来
        if self.phase in _BUSY and phase not in _BUSY:
            self.live, self.draft, self.box = None, "", None   # 没定稿就结束了（取消 / 出错）
        self.phase = phase

    def view(self) -> View:
        if self.live is not None:
            if self.box:                          # VRChat 里显示什么，这里就是什么
                return View(SPEAKING, self.box)
            if self.box == "" and self.message is not None:
                # VRChat 里没有实时内容：留着上一条，识别到的放小字
                text, pages, _note = self.message
                said = "".join(self.live).strip()
                return View(SENT, text, note=tr("识别中：{phrase}", phrase=said[-40:]),
                            pages=pages)
            if self.draft:                        # 上面译文，下面灰着的是原文
                return View(SPEAKING, self.draft + "\n", "".join(self.live))
            return View(SPEAKING, *self.live)
        if self.pending:
            return View(WAITING, " ".join(text for text, _at in self.pending))
        if self.message is not None:
            text, pages, note = self.message
            return View(SENT, text, note=note, pages=pages)
        if self.phase in _BUSY:
            return View(LISTENING)
        return View(IDLE)


class BubbleEditor(QTextEdit):
    """直接在气泡里打字：自己是透明的，气泡还是那只气泡，跟着字数长大缩小。

    回车或点别处保存，Shift+回车换行，Esc 放弃。
    """

    committed = Signal(str)
    cancelled = Signal()
    #: 字（含输入法还没上屏的拼音）变了，气泡该重排了
    reflow = Signal()

    def __init__(self, text: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.preedit = ""
        self.setAcceptRichText(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(0)
        option = QTextOption(Qt.AlignmentFlag.AlignHCenter)
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDefaultTextOption(option)
        self.set_pixel_size(FONT_SIZES[0])
        self.setPlainText(text)
        self.setAccessibleName(tr("修正气泡内容"))
        self.textChanged.connect(self._limit)
        self.textChanged.connect(self.reflow)
        self.moveCursor(QTextCursor.MoveOperation.End)
        self._closed = False
        #: 落在这里的点击（气泡自己的边距）不算点别处
        self.keeps: Callable[[QPointF], bool] = lambda _global: False
        application = QApplication.instance()
        if application is not None:
            # 点在空白、文字这类不抢焦点的地方不会有 focusOut，得盯着全局的按下
            application.installEventFilter(self)

    def set_pixel_size(self, size: int) -> None:
        if getattr(self, "_size", 0) == size:
            return
        self._size = size
        # 字号写在样式表里：全局样式表的字号会盖掉 setFont
        self.setStyleSheet(
            f"QTextEdit {{ background: transparent; color: {TEXT}; border: 0; padding: 0;"
            f" min-height: 0; font-size: {size}px; selection-background-color:"
            f" {current_tokens().accent}; }}")

    def inputMethodEvent(self, event: QInputMethodEvent) -> None:
        super().inputMethodEvent(event)
        self.preedit = event.preeditString()
        self.reflow.emit()

    def close_edit(self) -> None:
        """收尾了：之后的失焦、别处点击都不再算数。"""
        self._closed = True
        application = QApplication.instance()
        if application is not None:
            application.removeEventFilter(self)

    def commit(self) -> None:
        """保存并结束；删空了当作放弃（chatbox 发不了空消息）。"""
        if self._closed:
            return
        self.close_edit()
        text = self.toPlainText()
        if text.strip():
            self.committed.emit(text)
        else:
            self.cancelled.emit()

    def _is_outside(self, watched: QObject, event: QEvent) -> bool:
        if not isinstance(watched, QWidget) or watched is self or self.isAncestorOf(watched):
            return False
        if isinstance(event, QMouseEvent) and self.keeps(event.globalPosition()):
            return False
        if QApplication.activePopupWidget() is not None:       # 输入框自己的右键菜单
            return False
        if watched.isAncestorOf(self) and isinstance(event, QMouseEvent):
            # 输入框没收下的按下会传给父控件：落点还在框里就不算点别处
            point = self.mapFromGlobal(event.globalPosition().toPoint())
            return not self.rect().contains(point)
        return True

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (event.type() in (QEvent.Type.MouseButtonPress,
                             QEvent.Type.NonClientAreaMouseButtonPress)
                and self._is_outside(watched, event)):
            self.commit()
        return super().eventFilter(watched, event)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        if event.reason() != Qt.FocusReason.PopupFocusReason:  # 切去别的窗口也算点别处
            self.commit()

    def _limit(self) -> None:
        text = self.toPlainText()
        if len(text) > CHATBOX_LIMIT:
            self.setPlainText(text[:CHATBOX_LIMIT])
            self.moveCursor(QTextCursor.MoveOperation.End)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
        elif (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.commit()
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def event(self, event: QEvent) -> bool:
        if (event.type() == QEvent.Type.ShortcutOverride
                and isinstance(event, QKeyEvent) and event.key() == Qt.Key.Key_Escape):
            event.accept()
            return True
        return super().event(event)


class ChatboxBubble(QWidget):
    #: 点了一下可以改的气泡（发出去的那条，或空着的）
    edit_requested = Signal()
    editor: BubbleEditor | None = None
    #: 指着能改的气泡时贴在它下面的一行小字
    hover_hint = ""
    _hover = False

    def hovering(self) -> bool:
        return self._hover and self.editor is None and self.view().mode in (IDLE, SENT)

    def _set_hover(self, hover: bool) -> None:
        if hover:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()
        if hover != self._hover:
            self._hover = hover
            self.update()

    def foot_note(self, view: View) -> str:
        """气泡左下角那行：悬停时是修改提示，平时是附注。"""
        return self.hover_hint if self.hovering() and self.hover_hint else view.note

    def edit(self) -> BubbleEditor | None:
        """在发出去的那条上直接改；气泡空着就从头打字。正在出第一句时返回 None。"""
        if self.state.message is None and self.view().mode != IDLE:
            return None
        if self.editor is None:
            text = self.state.message[0] if self.state.message is not None else ""
            self.editor = BubbleEditor(text, self)
            self.editor.keeps = self._inside_bubble
            self.editor.reflow.connect(self._place_editor)
            self._set_hover(False)
            self._place_editor()
            self.editor.show()
        self.editor.setFocus()
        return self.editor

    def _inside_bubble(self, point: QPointF) -> bool:
        return self.isVisible() and self._body.contains(self.mapFromGlobal(point))

    def end_edit(self, text: str | None = None) -> None:
        editor, self.editor = self.editor, None
        if editor is not None:
            editor.close_edit()
            editor.hide()
            editor.deleteLater()
        if text:
            _old, pages, note = self.state.message or ("", 1, "")
            self.state.message = (text, pages, note)
            if not self.state.message_at:         # 从空气泡打出来的：下次开麦时照样收起
                self.state.message_at = time.monotonic()
        self.state.pending.clear()
        self._sync()
        self.update()

    def _place_editor(self) -> None:
        """按现在的字排气泡，把透明的输入框正好放在字的位置上。"""
        if self.editor is None:
            return
        layout = self._layout(self._editing_view())
        assert layout.document is not None
        self._body = layout.body
        self.editor.set_pixel_size(layout.document.defaultFont().pixelSize())
        width = int(layout.text_w) + CARET_W
        self.editor.setGeometry(round(layout.body.center().x() - width / 2),
                                round(layout.body.top() + PAD_Y), width,
                                int(layout.text_h) + 2)
        self.editor.ensureCursorVisible()
        self.update()

    def _editing_view(self) -> View:
        assert self.editor is not None
        note = self.state.message[2] if self.state.message is not None else ""
        cursor = self.editor.textCursor().position()
        text = self.editor.toPlainText()
        return View(EDITING, text[:cursor] + self.editor.preedit + text[cursor:], note=note)

    def resizeEvent(self, event) -> None:
        self._place_editor()
        super().resizeEvent(event)

    def _clickable(self, point: QPointF) -> bool:
        """指着一只能改（发出去的或空着的）、还没在改的气泡。"""
        return (self.editor is None and self.view().mode in (IDLE, SENT)
                and self._body.contains(point))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._set_hover(self._clickable(event.position()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._set_hover(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._pressed = (event.button() == Qt.MouseButton.LeftButton
                         and self._clickable(event.position()))
        if self._pressed:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        pressed, self._pressed = self._pressed, False
        if pressed and self._clickable(event.position()):
            self._set_hover(False)
            self.edit_requested.emit()
            return
        super().mouseReleaseEvent(event)

    def __init__(self, idle_text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.idle_text = idle_text
        self.state = BubbleState()
        self._step = 0
        self._shown = View(IDLE)
        self._body = QRectF()                   # 上一次画出来的气泡框，点击只认它
        self._pressed = False
        self.setMouseTracking(True)
        self.setFixedHeight(HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._timer = QTimer(self)
        self._timer.setInterval(DOTS_MS)
        self._timer.timeout.connect(self._animate)

    def sizeHint(self) -> QSize:
        return QSize(MAX_BUBBLE_W, HEIGHT)

    def minimumSizeHint(self) -> QSize:
        return QSize(240, HEIGHT)

    # ---------- 输入 ----------
    def set_caption(self, stable: str, tentative: str = "", final: bool = False) -> None:
        self.state.caption(stable, tentative, final)
        self._sync()

    def set_box(self, text: str) -> None:
        self.state.box = text
        self._sync()

    def set_draft(self, text: str) -> None:
        self.state.draft = text.strip()
        self._sync()

    def show_sent(self, text: str, src: str = "", pages: int = 1, note: str = "") -> None:
        self.state.sent(text, src, pages, note)
        self._sync()

    def set_phase(self, phase: str, recording_s: float = 0.0) -> None:
        self.state.set_phase(phase, recording_s)
        self._sync()

    def reset(self) -> None:
        self.state.reset()
        self._sync()

    def view(self) -> View:
        return self.state.view()

    # ---------- 刷新 ----------
    def _sync(self) -> None:
        view = self.view()
        animate = view.mode in (LISTENING, WAITING)
        if animate != self._timer.isActive():
            if animate:
                self._timer.start()
            else:
                self._timer.stop()
        if view != self._shown:
            self._shown = view
            self.setAccessibleDescription(view.stable + view.tentative)
            self.update()

    def _animate(self) -> None:
        self._step += 1
        if self.isVisible():
            self.update()

    # ---------- 绘制 ----------
    def _document(self, view: View, width: float, height: float) -> QTextDocument:
        """排版气泡里的字：装不下就缩字号。"""
        if view.mode == IDLE:
            parts = [(tr(self.idle_text), FADED)]
        elif view.mode == WAITING:
            parts = [(view.stable, FADED)]
        else:
            parts = [(view.stable, TEXT), (view.tentative, FADED)]
        body = "".join(f'<span style="color:{color}">'
                       f'{html.escape(text).replace(chr(10), "<br>")}</span>'
                       for text, color in parts if text)
        document = QTextDocument(self)
        document.setDocumentMargin(0)
        option = QTextOption(Qt.AlignmentFlag.AlignHCenter)
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        document.setDefaultTextOption(option)
        if view.mode == EDITING:
            document.setPlainText(view.stable)      # 打字时行尾空格也得算宽度
        else:
            document.setHtml(body)
        limit = IDLE_FONT_MAX if view.mode == IDLE else FONT_SIZES[0]
        sizes = [size for size in FONT_SIZES if size <= limit]
        for size in sizes:
            font = QFont(self.font())
            font.setPixelSize(size)
            document.setDefaultFont(font)
            document.setTextWidth(-1)
            document.setTextWidth(min(width, document.idealWidth() + 1))
            if document.size().height() <= height:
                break
        return document

    def _layout(self, view: View) -> Layout:
        dots = view.mode in (LISTENING, WAITING)
        max_w = min(float(MAX_BUBBLE_W), float(self.width()))
        avail_h = HEIGHT - TAIL_H - FOOT_H - PAD_Y * 2
        dot_h = 14.0 if dots else 0.0
        document = None
        text_w = text_h = 0.0
        if view.mode != LISTENING:
            document = self._document(view, max_w - PAD_X * 2 - CARET_W, avail_h - dot_h)
            text_w = document.textWidth()
            text_h = min(document.size().height(), avail_h - dot_h)
        width = max(MIN_BUBBLE_W, min(max_w, text_w + PAD_X * 2))
        height = text_h + dot_h + PAD_Y * 2
        left = (self.width() - width) / 2
        top = max(0.0, (HEIGHT - height - TAIL_H - FOOT_H) / 2)
        return Layout(QRectF(left, top, width, height), document, text_w, text_h, dot_h)

    def paintEvent(self, event) -> None:
        editing = self.editor is not None
        view = self._editing_view() if editing else self.view()
        dots = view.mode in (LISTENING, WAITING)
        layout = self._layout(view)
        document, text_w, text_h = layout.document, layout.text_w, layout.text_h
        dot_h = layout.dot_h
        left, top = layout.body.left(), layout.body.top()
        width, height = layout.body.width(), layout.body.height()

        self._body = layout.body
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(left, top, width, height), RADIUS, RADIUS)
        tail = QPainterPath()
        middle, bottom = self.width() / 2, top + height
        tail.moveTo(QPointF(middle - TAIL_W / 2, bottom - 1))
        tail.lineTo(QPointF(middle, bottom + TAIL_H))
        tail.lineTo(QPointF(middle + TAIL_W / 2, bottom - 1))
        tail.closeSubpath()
        shape = path.united(tail)
        painter.fillPath(shape, BUBBLE_BG)
        edge = QColor(current_tokens().accent) if editing or self.hovering() else BUBBLE_EDGE
        painter.strokePath(shape, QPen(edge, 1.0))

        if document is not None and not editing:    # 改着的时候字由输入框画
            painter.save()
            painter.translate(left + (width - text_w) / 2, top + PAD_Y)
            painter.setClipRect(QRectF(0, 0, text_w, text_h))
            # 缩到最小还装不下：露出结尾（正在说的时候最新的字最要紧）
            painter.translate(0, min(0.0, text_h - document.size().height()))
            document.drawContents(painter)
            painter.restore()
        if dots:
            painter.setPen(Qt.PenStyle.NoPen)
            center_y = bottom - PAD_Y - dot_h / 2
            for index in range(3):
                lit = (self._step // 2) % 3 == index
                painter.setBrush(QColor(TEXT if lit else FADED))
                radius = 3.6 if lit else 2.8
                painter.drawEllipse(QPointF(middle + (index - 1) * 12, center_y), radius, radius)

        font = QFont(self.font())
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor(current_tokens().dim))
        metrics = painter.fontMetrics()
        under = bottom + FOOT_GAP
        align = Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
        note = self.foot_note(view)
        if note:                                  # 贴气泡左下角，窄气泡时让开尾巴往外伸
            need = metrics.horizontalAdvance(note) + 2
            end = min(middle - TAIL_W, left + need + 4)
            painter.drawText(QRectF(max(0.0, end - need), under, need, FOOT_H), align, note)
        count = len(view.stable) + len(view.tentative)
        if view.mode in (SPEAKING, SENT, EDITING) and count:
            label = f"{count}/{CHATBOX_LIMIT}"
            if view.pages > 1:
                label = tr("第 {n} 页", n=view.pages) + " · " + label
            need = metrics.horizontalAdvance(label) + 2
            right = min(float(self.width()), max(left + width - 4, middle + TAIL_W + need))
            painter.drawText(QRectF(right - need, under, need, FOOT_H), align, label)
        painter.end()
