"""表单用的小控件：开关、「?」说明点、滚轮不乱改值的下拉框与数字框。"""

from __future__ import annotations

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
)
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPalette, QPen, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QDoubleSpinBox,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QWidget,
)

from ...i18n import tr
from ..theme import current_tokens
from .bubble import tips

#: 「?」气泡停留时长：够读完一段说明，又不至于一直挡着

TRACK_W, TRACK_H, KNOB = 40, 22, 16
#: 下拉框最窄能收到多宽
COMBO_MIN_W = 140


class ToggleSwitch(QAbstractButton):
    """40×22 的开关，可带文字（文字在右边，点文字也能切换）。"""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setText(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._pos = 0.0
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def _get_knob(self) -> float:
        return self._pos

    def _set_knob(self, value: float) -> None:
        self._pos = float(value)
        self.update()

    knob = Property(float, _get_knob, _set_knob)

    def setChecked(self, checked: bool) -> None:
        """代码里设值不播动画（回填设置时一页几十个开关一起动会很乱）。"""
        blocked = self.signalsBlocked()
        super().setChecked(checked)
        if blocked or not self.isVisible():
            self._anim.stop()
            self._set_knob(1.0 if checked else 0.0)

    def _animate(self, checked: bool) -> None:
        self._anim.stop()
        if not self.isVisible():
            self._set_knob(1.0 if checked else 0.0)
            return
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._set_knob(1.0 if self.isChecked() else 0.0)

    def sizeHint(self) -> QSize:
        text = self.text()
        width = TRACK_W
        if text:
            width += 10 + QFontMetrics(self.font()).horizontalAdvance(text)
        return QSize(width, max(TRACK_H, QFontMetrics(self.font()).height() + 4))

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        y = (self.height() - TRACK_H) / 2
        track = QRectF(0, y, TRACK_W, TRACK_H)
        on, off = QColor(t.accent), QColor(t.off)
        mix = self._pos
        color = QColor(round(off.red() + (on.red() - off.red()) * mix),
                       round(off.green() + (on.green() - off.green()) * mix),
                       round(off.blue() + (on.blue() - off.blue()) * mix))
        if not self.isEnabled():
            color.setAlphaF(0.45)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(track, TRACK_H / 2, TRACK_H / 2)
        x = 3 + (TRACK_W - KNOB - 6) * mix
        painter.setBrush(QColor("#ffffff"))
        painter.drawEllipse(QRectF(x, y + 3, KNOB, KNOB))
        text = self.text()
        if text:
            painter.setPen(QColor(t.text if self.isEnabled() else t.dim))
            painter.setFont(self.font())
            rect = QRect(TRACK_W + 10, 0, self.width() - TRACK_W - 10, self.height())
            painter.drawText(rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                             text)
        painter.end()

    def hitButton(self, pos: QPoint) -> bool:
        return self.rect().contains(pos)


#: 「?」里的说明：一段，或者几段（各占一行）。都是中文原文
Tip = str | tuple[str, ...]


class HelpDot(QAbstractButton):
    """「?」小圆点：点一下出说明，移开、点别处就收。"""

    def __init__(self, tip: Tip, parent: QWidget | None = None, **kw: object) -> None:
        super().__init__(parent)
        self._tip, self._kw = tip, kw
        self.setFixedSize(18, 18)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(self._text())
        self.clicked.connect(self.explain)

    def _text(self) -> str:
        parts = (self._tip,) if isinstance(self._tip, str) else self._tip
        return "\n".join(tr(part, **self._kw) for part in parts)

    def set_tip(self, tip: Tip) -> None:
        """换一段说明（比如换了模型）。"""
        self._tip = tip
        self.setAccessibleName(self._text())

    def set_values(self, **kw: object) -> None:
        """说明里带的占位内容变了（比如热键改了）。"""
        self._kw = kw
        self.setAccessibleName(self._text())

    def explain(self) -> None:
        tips().show_for(self, self._text())
        self.update()

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        hovered = self.underMouse() or tips().showing(self)
        painter.setPen(QColor(t.accent if hovered else t.dim))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QRectF(1.5, 1.5, 15, 15))
        font = self.font()
        font.setPixelSize(11)
        font.setWeight(font.Weight.Medium)
        painter.setFont(font)
        painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), "?")
        painter.end()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        if tips().showing(self):
            tips().hide()
        self.update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        if tips().showing(self):
            tips().hide()


class _NoWheelMixin:
    """滚轮滑过时只滚页面，不改值（没拿到焦点就把滚轮交给外层滚动区）。

    要防的是：用户只想把设置页滚下去，下拉框和数字框却被悄悄改了。
    """

    def _wheel(self, event: QWheelEvent, base) -> None:
        widget: QWidget = self  # type: ignore[assignment]
        if widget.hasFocus():
            base(event)
        else:
            event.ignore()


class Slider(QSlider, _NoWheelMixin):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setProperty("role", "setting")
        #: 音量这类滑块：鼠标放上去就能用滚轮调，不用先点一下
        self.hover_wheel = False

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self.hover_wheel:
            super().wheelEvent(event)
            return
        self._wheel(event, super().wheelEvent)


def harden_popup(combo: QComboBox) -> None:
    """下拉列表的底色和字色直接写进调色板，不单靠样式表。

    个别机器上样式表给弹出层的背景画不出来，露出系统的浅色底，浅色字叠在上面
    就成了一片发白、隐约看得见字。调色板和自动填充不走样式表，两边都设就稳了。
    """
    t = current_tokens()
    for widget in (combo.view(), combo.view().viewport(), combo.view().parentWidget()):
        if widget is None:
            continue
        palette = widget.palette()
        for role in (QPalette.ColorRole.Base, QPalette.ColorRole.Window,
                     QPalette.ColorRole.AlternateBase):
            palette.setColor(role, QColor(t.surface))
        for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText):
            palette.setColor(role, QColor(t.text))
        widget.setPalette(palette)
        widget.setAutoFillBackground(True)


def keep_scrollbar(scroll: QScrollArea) -> None:
    """竖滚动条一直占着位置：展开设置后它冒出来，整页就不会跟着横向挪。没得滚时不画滑块。"""
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
    bar = scroll.verticalScrollBar()

    def mark(low: int, high: int) -> None:
        bar.setProperty("idle", "true" if high <= low else "false")
        bar.style().unpolish(bar)
        bar.style().polish(bar)

    bar.rangeChanged.connect(mark)
    mark(bar.minimum(), bar.maximum())


class Combo(QComboBox, _NoWheelMixin):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContentsOnFirstShow)

    def minimumSizeHint(self) -> QSize:
        """窗口窄或译文长时允许收窄（内容省略显示），免得把整页撑出可视区。"""
        hint = super().minimumSizeHint()
        return QSize(min(hint.width(), COMBO_MIN_W), hint.height())

    def showPopup(self) -> None:
        # 框收窄了，展开的列表仍按内容宽度给
        self.view().setMinimumWidth(super().sizeHint().width())
        harden_popup(self)
        super().showPopup()

    def wheelEvent(self, event: QWheelEvent) -> None:
        self._wheel(event, super().wheelEvent)

    def paintEvent(self, event) -> None:
        """QSS 把原生下拉箭头去掉了（它在深色底上是一块灰），这里自己画个细线 V。"""
        super().paintEvent(event)
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(t.dim if self.isEnabled() else t.off), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        cx, cy = self.width() - 14, self.height() / 2
        painter.drawPolyline([QPointF(cx - 4, cy - 2), QPointF(cx, cy + 2),
                              QPointF(cx + 4, cy - 2)])
        painter.end()


class SpinBox(QSpinBox, _NoWheelMixin):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)

    def wheelEvent(self, event: QWheelEvent) -> None:
        self._wheel(event, super().wheelEvent)


class DoubleSpinBox(QDoubleSpinBox, _NoWheelMixin):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)

    def wheelEvent(self, event: QWheelEvent) -> None:
        self._wheel(event, super().wheelEvent)
