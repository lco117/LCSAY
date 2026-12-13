"""首页中间那只仿 VRChat 的聊天气泡：里面永远是 VRChat 屏幕上现在那串字。

只管麦克风通道。样子是自己画的（深色半透明圆角框 + 小尾巴 + 居中白字），不用任何游戏素材；
两套主题里它都是深色的，和游戏里一致。气泡在控件里上下居中，附注和字数贴着气泡底边：
附注在尾巴左边，字数在尾巴右边。
鼠标指着能改的气泡时，描边换成主题色，附注的位置临时换成修改提示。

气泡里的字只在真的发给 VRChat 时才换（定稿、翻页的每一页、边说边翻的半句）。
正在识别、等翻译这些状态只写在气泡下面的附注里，不动气泡里的字。

状态逻辑单独放在 `BubbleState`（不碰绘图，好单测）。
"""

from __future__ import annotations

import html
import time
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, Signal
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
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QWidget,
)

from ...i18n import tr
from ..theme import current_tokens

#: VRChat 聊天框一条最多的字符数
CHATBOX_LIMIT = 144
#: 定稿后这么久还没等到译文，附注就不再写「翻译中」（那句多半被丢掉了）
PENDING_TIMEOUT_S = 15.0
HEIGHT = 114
CLEAR_H, CLEAR_GAP = 20, 8     # 气泡左下角的清空按钮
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
PHRASE_TAIL = 40               # 附注里最多带这么多字的原文
#: 开着麦、还什么都没发出去时气泡里的占位字
BUSY_PLACEHOLDER = "发出去的内容显示在这里"

IDLE, SENT = "idle", "sent"
EDITING = "editing"              # 正在气泡里改字
CARET_W = 3                      # 输入框比字宽一点，光标才露得出来
_BUSY = ("recording", "finalizing")


@dataclass(frozen=True)
class View:
    mode: str
    text: str = ""
    note: str = ""
    page: int = 1
    pages: int = 1


@dataclass
class Layout:
    body: QRectF
    document: QTextDocument | None
    text_w: float
    text_h: float


class BubbleState:
    def __init__(self) -> None:
        self.reset()
        self.phase = ""

    def reset(self) -> None:
        self.live = ""                                   # 正在识别的这句
        self.pending: list[tuple[str, float]] = []       # (定稿原文, 定稿时刻)
        self.message: tuple[str, int, int, str] | None = None   # (内容, 第几页, 共几页, 附注)
        self._paged: list[str] = []                      # 翻页时已经上屏、不用再等的原文

    def caption(self, stable: str, tentative: str, final: bool,
                now: float | None = None) -> None:
        if final:
            self.live = ""
            if stable:
                self.pending.append((stable, time.monotonic() if now is None else now))
        else:
            self.live = (stable + tentative).strip()

    def live_box(self, text: str) -> None:
        """边说边翻：这串半句已经发到 VRChat 上了。空串 = 这次没发，屏幕上还是原来那条。"""
        if text:
            self.message = (text, 1, 1, "")

    def page(self, text: str, page: int, pages: int, sources: tuple[str, ...] = ()) -> None:
        """一页刚发到 VRChat（长句翻页时每页各来一次）。"""
        for src in sources:
            if self._drop_pending(src):
                self._paged.append(src)
        del self._paged[:-8]
        self.message = (text, max(1, page), max(1, pages), "")

    def _drop_pending(self, src: str) -> bool:
        for index, (waiting, _at) in enumerate(self.pending):
            if src and (src in waiting or waiting in src):
                del self.pending[:index + 1]
                return True
        return False

    def sent(self, text: str, src: str = "", pages: int = 1, note: str = "") -> None:
        """一句发出去了（或确定发不出去了）：它和排在它前面的定稿都不用再等。"""
        if src in self._paged:
            self._paged.remove(src)              # 翻页时已经划掉了，别误伤后面排着的
        elif not self._drop_pending(src):
            self.pending.clear()
        self.message = (text, max(1, pages), max(1, pages), note)

    def set_phase(self, phase: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self.pending = [p for p in self.pending if now - p[1] < PENDING_TIMEOUT_S]
        if self.phase in _BUSY and phase not in _BUSY:
            self.live = ""                       # 没定稿就结束了（取消 / 出错）
        self.phase = phase

    @property
    def busy(self) -> bool:
        """有话还在路上（在录、在识别、在翻译）。"""
        return bool(self.live or self.pending or self.phase in _BUSY)

    def status(self) -> str:
        """气泡下面那句进行中的状态；没有在忙是空串。"""
        if self.live:
            return tr("识别中：{phrase}", phrase=self.live[-PHRASE_TAIL:])
        if self.pending:
            said = " ".join(text for text, _at in self.pending)
            return tr("翻译中：{phrase}", phrase=said[-PHRASE_TAIL:])
        return tr("识别中…") if self.phase in _BUSY else ""

    def view(self) -> View:
        status = self.status()
        if self.message is None:
            return View(IDLE, tr(BUSY_PLACEHOLDER) if status else "", status)
        text, page, pages, note = self.message
        return View(SENT, text, status or note, page, pages)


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
        self.original = text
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
        """保存并结束；删空了就是清空气泡（提交空串）。本来就空、什么也没打则算放弃。"""
        if self._closed:
            return
        self.close_edit()
        text = self.toPlainText()
        if text.strip():
            self.committed.emit(text)
        elif self.original.strip():
            self.committed.emit("")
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
    #: 点了「清空」
    clear_requested = Signal()
    editor: BubbleEditor | None = None
    #: 指着能改的气泡时贴在它下面的一行小字
    hover_hint = ""
    _hover = False

    def hovering(self) -> bool:
        return self._hover and self.editor is None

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
        """在发出去的那条上直接改；气泡空着就从头打字。第一句还在路上时返回 None。"""
        if self.state.message is None and self.state.busy:
            return None
        if self.editor is None:
            text = self.state.message[0] if self.state.message is not None else ""
            self.editor = BubbleEditor(text, self)
            self.editor.keeps = self._inside_bubble
            self.editor.reflow.connect(self._place_editor)
            self._set_hover(False)
            self.clear_button.hide()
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
            _old, page, pages, note = self.state.message or ("", 1, 1, "")
            self.state.message = (text, page, pages, note)
        elif text is not None:                  # 删空了保存：气泡就是清空的
            self.state.message = None
        self.state.pending.clear()
        self._sync()
        self._place_clear()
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
        note = self.state.message[3] if self.state.message is not None else ""
        cursor = self.editor.textCursor().position()
        text = self.editor.toPlainText()
        return View(EDITING, text[:cursor] + self.editor.preedit + text[cursor:], note)

    def _place_clear(self) -> None:
        """「清空」在气泡左下角（字数在右下角）；气泡里有内容、又没在改的时候才出现。"""
        button = self.clear_button
        shown = self.editor is None and self.state.message is not None
        if shown:
            body = self._layout(self.view()).body
            # 左缘对齐气泡；气泡窄时往左让开尾巴
            left = max(0.0, min(body.left(), self.width() / 2 - TAIL_W - button.width()))
            top = body.bottom() + FOOT_GAP + (FOOT_H - CLEAR_H) / 2
            button.move(round(left),
                        min(self.height() - CLEAR_H, round(top)))
        button.setVisible(shown)

    def _foot_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(11)
        return font

    def _count_label(self, view: View) -> str:
        """气泡右下角的字数（翻页时带页码）。"""
        if view.mode not in (SENT, EDITING) or not view.text:
            return ""
        label = f"{len(view.text)}/{CHATBOX_LIMIT}"
        if view.pages > 1:
            label = tr("第 {n} 页", n=view.page) + " · " + label
        return label

    def _note_span(self, left: float, middle: float, need: int) -> tuple[float, float]:
        """附注画在哪一段（起点, 终点）。有「清空」按钮时让开它：取它右边和左边里宽的那段。"""
        end = min(middle - TAIL_W, left + need + 4)
        if self.clear_button.isHidden():
            return max(0.0, end - need), end
        after = self.clear_button.geometry().right() + CLEAR_GAP
        before = self.clear_button.x() - CLEAR_GAP
        if middle - TAIL_W - after >= min(float(need), before):
            return after, min(middle - TAIL_W, after + need)
        return max(0.0, before - need), before

    def resizeEvent(self, event) -> None:
        self._place_editor()
        self._place_clear()
        super().resizeEvent(event)

    def _clickable(self, point: QPointF) -> bool:
        """指着一只能改（发出去的或空着的）、还没在改的气泡。"""
        return self.editor is None and self._body.contains(point)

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
        self._shown = View(IDLE)
        self._body = QRectF()                   # 上一次画出来的气泡框，点击只认它
        self._pressed = False
        self.setMouseTracking(True)
        self.setFixedHeight(HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.clear_button = QPushButton(tr("清空"), self)
        self.clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_button.setToolTip(tr("清空气泡"))
        self.clear_button.setAccessibleName(tr("清空气泡"))
        self.clear_button.setStyleSheet(
            "QPushButton { min-height: 0; padding: 0 10px; font-size: 11px; border-radius: 6px; }")
        self.clear_button.ensurePolished()
        self.clear_button.setFixedSize(self.clear_button.sizeHint().width(), CLEAR_H)
        self.clear_button.clicked.connect(lambda _c=False: self.clear_requested.emit())
        self.clear_button.hide()

    def sizeHint(self) -> QSize:
        return QSize(MAX_BUBBLE_W, HEIGHT)

    def minimumSizeHint(self) -> QSize:
        return QSize(240, HEIGHT)

    # ---------- 输入 ----------
    def set_caption(self, stable: str, tentative: str = "", final: bool = False) -> None:
        self.state.caption(stable, tentative, final)
        self._sync()

    def set_box(self, text: str) -> None:
        self.state.live_box(text)
        self._sync()

    def show_page(self, text: str, page: int, pages: int,
                  sources: tuple[str, ...] = ()) -> None:
        self.state.page(text, page, pages, sources)
        self._sync()

    def show_sent(self, text: str, src: str = "", pages: int = 1, note: str = "") -> None:
        self.state.sent(text, src, pages, note)
        self._sync()

    def set_phase(self, phase: str) -> None:
        self.state.set_phase(phase)
        self._sync()

    def reset(self) -> None:
        self.state.reset()
        self._sync()

    def view(self) -> View:
        return self.state.view()

    # ---------- 刷新 ----------
    def _sync(self) -> None:
        view = self.view()
        if view != self._shown:
            self._shown = view
            self.setAccessibleDescription(view.text)
            self.update()
        self._place_clear()

    # ---------- 绘制 ----------
    def _document(self, view: View, width: float, height: float) -> QTextDocument:
        """排版气泡里的字：装不下就缩字号。"""
        if view.mode == IDLE:
            body, color = view.text or tr(self.idle_text), FADED
        else:
            body, color = view.text, TEXT
        body = (f'<span style="color:{color}">'
                f'{html.escape(body).replace(chr(10), "<br>")}</span>')
        document = QTextDocument(self)
        document.setDocumentMargin(0)
        option = QTextOption(Qt.AlignmentFlag.AlignHCenter)
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        document.setDefaultTextOption(option)
        if view.mode == EDITING:
            document.setPlainText(view.text)        # 打字时行尾空格也得算宽度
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
        max_w = min(float(MAX_BUBBLE_W), float(self.width()))
        avail_h = HEIGHT - TAIL_H - FOOT_H - PAD_Y * 2
        document = self._document(view, max_w - PAD_X * 2 - CARET_W, avail_h)
        text_w = document.textWidth()
        text_h = min(document.size().height(), avail_h)
        width = max(MIN_BUBBLE_W, min(max_w, text_w + PAD_X * 2))
        height = text_h + PAD_Y * 2
        left = (self.width() - width) / 2
        top = max(0.0, (HEIGHT - height - TAIL_H - FOOT_H) / 2)
        return Layout(QRectF(left, top, width, height), document, text_w, text_h)

    def paintEvent(self, event) -> None:
        editing = self.editor is not None
        view = self._editing_view() if editing else self.view()
        layout = self._layout(view)
        document, text_w, text_h = layout.document, layout.text_w, layout.text_h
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
            # 缩到最小还装不下：露出结尾
            painter.translate(0, min(0.0, text_h - document.size().height()))
            document.drawContents(painter)
            painter.restore()

        painter.setFont(self._foot_font())
        painter.setPen(QColor(current_tokens().dim))
        metrics = painter.fontMetrics()
        under = bottom + FOOT_GAP
        align = Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
        note = self.foot_note(view)
        if note:                                  # 贴气泡左下角，窄气泡时让开尾巴往外伸
            # 放不下时省掉开头：最新识别到的字在末尾
            need = metrics.horizontalAdvance(note) + 2
            start, end = self._note_span(left, middle, need)
            note = metrics.elidedText(note, Qt.TextElideMode.ElideLeft,
                                      max(0, int(end - start)))
            painter.drawText(QRectF(start, under, end - start, FOOT_H), align, note)
        label = self._count_label(view)
        if label:
            need = metrics.horizontalAdvance(label) + 2
            right = min(float(self.width()), max(left + width - 4, middle + TAIL_W + need))
            painter.drawText(QRectF(right - need, under, need, FOOT_H), align, label)
        painter.end()
