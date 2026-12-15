"""首页通道卡标题行右侧的小胶囊：「风格 原样 ▾」「设备 自动 ▾」。

值不省略：标题行里放得下就靠右，放不下整只胶囊换到标题下面一行，还放不下就在胶囊里折行。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from ..theme import current_tokens
from .controls import Combo, harden_popup

HEIGHT = 24
PAD = 10
GAP = 5
ARROW = "▾"
ROW_GAP = 8                      # 标题、胶囊、开关之间
_WRAP = Qt.TextFlag.TextWordWrap | Qt.TextFlag.TextWrapAnywhere
#: 全局样式表给下拉框和按钮定了内边距与最小高度，胶囊整个自己画
_BARE = "{ min-height: 0; padding: 0; margin: 0; border: 0; background: transparent; }"


def _rgba(value: str) -> QColor:
    """主题里的半透明色是样式表写法 `rgba(r,g,b,a)`，QColor 不认。"""
    if not value.startswith("rgba("):
        return QColor(value)
    red, green, blue, alpha = value[5:-1].split(",")
    color = QColor(int(red), int(green), int(blue))
    color.setAlphaF(float(alpha))
    return color


class _PillPaint:
    """画法与量尺寸；`label()` / `value()` 由具体控件给。混进 QWidget 子类里用。"""

    if TYPE_CHECKING:
        label: Callable[[], str]
        value: Callable[[], str]
        font: Callable[[], QFont]
        height: Callable[[], int]
        width: Callable[[], int]

    def _fonts(self) -> tuple[QFont, QFont]:
        plain = QFont(self.font())
        plain.setPixelSize(12)
        bold = QFont(plain)
        bold.setBold(True)
        return plain, bold

    def _fixed_width(self) -> int:
        """除了值以外占掉的宽度。"""
        plain, _bold = self._fonts()
        metrics = QFontMetrics(plain)
        return (2 * PAD + 2 * GAP + metrics.horizontalAdvance(self.label())
                + metrics.horizontalAdvance(ARROW))

    def wanted_width(self) -> int:
        """一行放下整个值要多宽。"""
        return self._fixed_width() + QFontMetrics(self._fonts()[1]).horizontalAdvance(
            self.value()) + 2

    def height_for(self, width: int) -> int:
        room = max(20, width - self._fixed_width())
        box = QFontMetrics(self._fonts()[1]).boundingRect(QRect(0, 0, room, 1000), _WRAP,
                                                          self.value())
        return max(HEIGHT, box.height() + 8)

    def _paint(self) -> None:
        assert isinstance(self, QWidget)
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(Qt.PenStyle.NoPen)                # 悬停不描边
        painter.setBrush(_rgba(t.accent_soft))
        radius = min(area.height() / 2, HEIGHT / 2)
        painter.drawRoundedRect(area, radius, radius)
        plain, bold = self._fonts()
        painter.setFont(plain)
        metrics = painter.fontMetrics()
        middle = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        label_w = metrics.horizontalAdvance(self.label())
        arrow_w = metrics.horizontalAdvance(ARROW)
        height = self.height()
        painter.setPen(QColor(t.dim))
        painter.drawText(QRect(PAD, 0, label_w, height), middle, self.label())
        painter.drawText(QRect(self.width() - PAD - arrow_w, 0, arrow_w, height), middle, ARROW)
        painter.setFont(bold)
        painter.setPen(QColor(t.text if self.isEnabled() else t.off))
        left = PAD + label_w + GAP
        room = self.width() - left - GAP - arrow_w - PAD
        painter.drawText(QRect(left, 0, room, height),
                         Qt.AlignmentFlag.AlignVCenter | _WRAP, self.value())
        painter.end()


class PillButton(QPushButton, _PillPaint):
    def __init__(self, label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._label = label
        self._value = ""
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(f"QPushButton {_BARE}")

    def label(self) -> str:
        return self._label

    def value(self) -> str:
        return self._value

    def set_value(self, value: str) -> None:
        self._value = value
        self.setText(f"{self._label} {value}")          # 读屏软件念的是它
        self.update()

    def minimumSizeHint(self) -> QSize:
        return QSize(80, HEIGHT)

    def paintEvent(self, _event) -> None:
        self._paint()


class PillCombo(Combo, _PillPaint):
    """胶囊样子的下拉框。空数据那项（自动）在胶囊上写短名，列表里仍是全称。"""

    def __init__(self, label: str, auto: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._label = label
        self._auto = auto
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(f"QComboBox {_BARE}")
        # 别的策略会让下拉框自己改大小，把标题行摆好的位置冲掉
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)

    def label(self) -> str:
        return self._label

    def value(self) -> str:
        if not self.currentData():
            return self._auto
        return self.currentText().replace("[Loopback]", "").strip()

    def minimumSizeHint(self) -> QSize:
        return QSize(80, HEIGHT)

    def sizeHint(self) -> QSize:
        return QSize(self.wanted_width(), HEIGHT)

    def showPopup(self) -> None:
        self.view().setMinimumWidth(self.view().sizeHintForColumn(0) + 32)   # 列表给全称
        harden_popup(self)
        QComboBox.showPopup(self)

    def paintEvent(self, _event) -> None:
        self._paint()


class TogglePill(QAbstractButton):
    """开关胶囊：关着是描边的「＋ 双语」，开着是实心的「✓ 双语」。挤不下时只剩一个「2」。"""

    def __init__(self, text: str, short: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText(text)
        self.short = short
        self.compact = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setBold(True)
        return font

    def _label(self) -> str:
        return f"{'✓' if self.isChecked() else '＋'} {self.text()}"

    def full_width(self) -> int:
        """开和关两种写法取宽的那个：切换时不跳。"""
        metrics = QFontMetrics(self._font())
        return max(metrics.horizontalAdvance(f"{mark} {self.text()}")
                   for mark in ("✓", "＋")) + 2 * PAD

    def sizeHint(self) -> QSize:
        return QSize(HEIGHT if self.compact else self.full_width(), HEIGHT)

    def minimumSizeHint(self) -> QSize:
        return QSize(HEIGHT, HEIGHT)

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        hot = self.underMouse() or self.hasFocus()
        if self.isChecked():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t.accent))
            ink = QColor(t.accent_fg)
        else:
            painter.setPen(QPen(QColor(t.accent if hot else t.border), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            ink = QColor(t.text if hot else t.dim)
        painter.drawRoundedRect(area, HEIGHT / 2, HEIGHT / 2)
        painter.setFont(self._font())
        painter.setPen(ink)
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                         self.short if self.compact else self._label())
        painter.end()


class ForkArrow(QWidget):
    """从左边中点分出两支箭头，指向右边上下两个框的中线。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.box_height = HEIGHT                 # 右边每个框的高度
        self.setFixedWidth(26)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(current_tokens().accent), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        middle, tip = self.height() / 2, self.width() - 1.5
        bend = self.width() * 0.55
        for end in (self.box_height / 2, self.height() - self.box_height / 2):
            path = QPainterPath(QPointF(1.0, middle))
            path.cubicTo(QPointF(bend, middle), QPointF(self.width() * 0.3, end),
                         QPointF(tip, end))
            painter.drawPath(path)
            painter.drawPolyline([QPointF(tip - 4, end - 3.5), QPointF(tip, end),
                                  QPointF(tip - 4, end + 3.5)])
        painter.end()


class TitleRow(QWidget):
    """标题 +（右侧）胶囊 + 可选的开关。胶囊放不下就换到下一行。"""

    def __init__(self, title: QLabel, pill: PillButton | PillCombo,
                 trailing: QWidget | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.title, self.pill, self.trailing = title, pill, trailing
        # 挤不下时尾部的开关胶囊先缩小，免得风格胶囊换行把卡片撑高
        for widget in (title, pill, trailing):
            if widget is not None:
                widget.setParent(self)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.wrapped = False
        self.setFixedHeight(HEIGHT)

    def _trail(self) -> QSize:
        return QSize(0, 0) if self.trailing is None else self.trailing.sizeHint()

    def minimumSizeHint(self) -> QSize:
        trail = (HEIGHT if isinstance(self.trailing, TogglePill) else self._trail().width())
        return QSize(self.title.sizeHint().width() + trail, self.height())

    def sizeHint(self) -> QSize:
        return QSize(self.minimumSizeHint().width() + self.pill.wanted_width() + 2 * ROW_GAP,
                     self.height())

    def relayout(self) -> None:
        self.title.ensurePolished()
        width = self.width()
        if isinstance(self.trailing, TogglePill):
            need = (self.title.sizeHint().width() + self.pill.wanted_width()
                    + self.trailing.full_width() + 2 * ROW_GAP)
            self.trailing.compact = need > width
            self.trailing.update()
        title, trail = self.title.sizeHint(), self._trail()
        first = max(HEIGHT, title.height(), trail.height())
        edge = width
        if self.trailing is not None:
            edge -= trail.width()
            self.trailing.setGeometry(edge, (first - trail.height()) // 2,
                                      trail.width(), trail.height())
            edge -= ROW_GAP
        wanted = self.pill.wanted_width()
        self.wrapped = wanted > edge - title.width() - ROW_GAP
        self.title.setGeometry(0, 0, min(title.width(), edge), first)
        if self.wrapped:
            pill_w = min(wanted, width)
            pill_h = self.pill.height_for(pill_w)
            self.pill.setGeometry(0, first + 4, pill_w, pill_h)
            total = first + 4 + pill_h
        else:
            self.pill.setGeometry(edge - wanted, (first - HEIGHT) // 2, wanted, HEIGHT)
            total = first
        if total != self.height():
            self.setFixedHeight(total)
        self.pill.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.relayout()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.relayout()
