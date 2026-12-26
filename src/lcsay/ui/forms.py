"""设置表单：分区卡片 + 「标签 / 控件」两列网格，控件直接绑定到 Settings 字段。

约定：
- 说明（`tip`，或 HELP_TIPS 里按标签查到的）收进标签后面的「?」，不另占一行；
- 控件一改就写回 `ctx.settings` 并防抖保存；
- 下拉框存的是内部值，显示的是 tr() 过的文案。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QSize, Qt
from PySide6.QtGui import QColor, QTextLayout, QTextOption
from PySide6.QtWidgets import (
    QAbstractButton,
    QColorDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..settings import LANG_LABELS
from ..ui_common import HELP_TIPS
from .context import AppContext
from .widgets.controls import (
    Combo,
    DoubleSpinBox,
    HelpDot,
    Slider,
    SpinBox,
    Tip,
    ToggleSwitch,
)
from .widgets.search_popup import SearchCombo

OnChange = Callable[[Any], None] | None
#: 行首标签超过这么宽就折行
LABEL_MAX_W = 190


def label_with_help(text: str, parent: QWidget | None = None, tip: Tip = "") -> QWidget:
    """行首标签；给了说明、或者 HELP_TIPS 里有这一条，就在后面挂个「?」。"""
    holder = QWidget(parent)
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(6)
    label = QLabel(tr(text), holder)
    label.setProperty("rowLabel", True)       # 设置搜索按这个认行首标签
    if label.fontMetrics().horizontalAdvance(label.text()) > LABEL_MAX_W:
        label.setWordWrap(True)                 # 德语、俄语的长标签折行，别把控件挤出去
        label.setFixedWidth(LABEL_MAX_W)
    row.addWidget(label)
    tip = tip or HELP_TIPS.get(text, "")
    if tip:
        row.addWidget(HelpDot(tip, holder))
    row.addStretch(1)
    return holder


def with_help(label: QLabel, more: str, parent: QWidget, **kw: object) -> QWidget:
    """一句话说明后面挂个「?」，细节点开看。"""
    return HintRow(label, HelpDot(more, parent, **kw), parent)


class HintRow(QWidget):
    """说明文字 +「?」：问号紧跟在最后一行的字后面，不甩到卡片最右边。"""

    GAP = 6

    def __init__(self, label: QLabel, dot: HelpDot, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.label, self.dot = label, dot
        label.setParent(self)
        dot.setParent(self)
        label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def _room(self, width: int) -> int:
        return max(40, width - self.dot.width() - self.GAP)

    def _last_line(self, room: int) -> tuple[float, float, float]:
        """按这个宽度折行后，最后一行的 (字尾横坐标, 行顶, 行高)。"""
        self.label.ensurePolished()
        layout = QTextLayout(self.label.text().replace("\n", chr(0x2028)), self.label.font())
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WordWrap)
        layout.setTextOption(option)
        layout.beginLayout()
        end, top, height = 0.0, 0.0, float(self.label.fontMetrics().height())
        y = 0.0
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(room)
            end, top, height = line.naturalTextWidth(), y, line.height()
            y += line.height()
        layout.endLayout()
        return min(end, float(room)), top, height

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return max(self.dot.height(), self.label.heightForWidth(self._room(width)))

    def sizeHint(self) -> QSize:
        self.label.ensurePolished()
        width = (self.label.fontMetrics().horizontalAdvance(self.label.text())
                 + self.dot.width() + self.GAP + 2)
        width = min(width, 640)
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self) -> QSize:
        return QSize(160, self.dot.height())

    def place(self) -> None:
        room = self._room(self.width())
        height = self.heightForWidth(self.width())
        self.label.setGeometry(0, 0, room, height)
        end, top, line = self._last_line(room)
        y = max(0, min(round(top + (line - self.dot.height()) / 2), height - self.dot.height()))
        self.dot.move(round(end) + self.GAP, y)
        if self.minimumHeight() != height:
            self.setMinimumHeight(height)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.place()

    def event(self, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.Show, QEvent.Type.LayoutRequest):
            self.place()                        # 字换了（切语言、状态变化）跟着挪
        return super().event(event)


def lang_options(allow_auto: bool, with_code: bool = True) -> list[tuple[str, str]]:
    """语言下拉的选项：值是代码，显示「代码 名称」；窄的地方只显示名称。"""
    options = [(code, f"{code} {tr(name)}" if with_code else tr(name))
               for code, name in LANG_LABELS.items()]
    if allow_auto:
        options.insert(0, ("auto", f"auto {tr('自动')}" if with_code else tr("自动")))
    return options


def settle_layout() -> None:
    """把排队的排版请求做完；主窗口每次重画之前调一次。

    展开 / 收起几行设置时，Qt 当场按旧的页面高度排一遍（别的卡片被压扁或撑开），
    修正高度的请求却排在重画后面，于是错的那一帧会画出来，看着就是整页抖一下。
    """
    global _settling
    if _settling:
        return
    _settling = True
    try:
        for _ in range(_PASSES):    # 请求一层层往上传（卡片 → 页面 → 滚动区），一轮只走一层
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
    finally:
        _settling = False


_settling = False
_PASSES = 4


class AutoOption(QObject):
    """识别语言下拉里的「自动」：识别后端能自己判断语言时才有这一项。

    Edge 在线识别必须指定语言。原先选了自动的不改设置，这期间显示它实际用的中文，
    换回别的后端还是自动。
    """

    def __init__(self, ctx: AppContext, combo: Combo, key: str, label: str) -> None:
        super().__init__(combo)
        self.ctx, self.combo, self.key, self.label = ctx, combo, key, label
        ctx.saved.connect(self.sync)
        ctx.settings_changed.connect(self.sync)
        self.sync()

    def sync(self, _key: str = "") -> None:
        settings, combo = self.ctx.settings, self.combo
        english = settings.english_only_asr
        allowed = settings.asr_backend != "edge" and not english
        at = combo.findData("auto")
        value = "en" if english else getattr(settings, self.key)
        if value == "auto" and not allowed:
            value = "zh"
        combo.blockSignals(True)
        if allowed and at < 0:
            combo.insertItem(0, self.label, "auto")
        elif not allowed and at >= 0:
            combo.removeItem(at)
        combo.setCurrentIndex(max(0, combo.findData(value)))
        combo.blockSignals(False)
        combo.setEnabled(not english)


class Card(QFrame):
    """圆角卡片：标题 + 表单网格（`grid`）。

    说明有两种放法：`tip` 收在标题后面的「?」里，点开才看；`hint` 是标题下面一直显示的一行。
    """

    def __init__(self, title: str = "", hint: str = "", parent: QWidget | None = None,
                 more: str = "", tip: Tip = "") -> None:
        super().__init__(parent)
        self.setProperty("role", "card")
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 16, 20, 16)
        column.setSpacing(6)
        self.column = column                    # 要往卡片里放整块内容（不是表单行）时用
        self.title_label: QLabel | None = None
        self.title_tip: HelpDot | None = None
        if title:
            self.title_label = QLabel(tr(title), self)
            self.title_label.setProperty("role", "h2")
            if tip:
                self.title_tip = HelpDot(tip, self)
                column.addLayout(hbox(self.title_label, self.title_tip, -1))
            else:
                column.addWidget(self.title_label)
        if hint:
            hint_label = QLabel(tr(hint), self)
            hint_label.setProperty("role", "hint")
            hint_label.setWordWrap(True)
            column.addWidget(with_help(hint_label, more, self) if more else hint_label)
        if title or hint:
            column.addSpacing(6)
        self.grid = QGridLayout()
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(18)
        self.grid.setVerticalSpacing(10)
        self.grid.setColumnStretch(1, 1)
        column.addLayout(self.grid)

class FormBuilder:
    """往一个两列网格里逐行加设置项。`reload()` 把 settings 的当前值重新灌回控件。"""

    def __init__(self, ctx: AppContext, grid: QGridLayout, parent: QWidget) -> None:
        self.ctx = ctx
        self.grid = grid
        self.parent = parent
        self.row = grid.rowCount() if grid.count() else 0
        self.widgets: dict[str, QWidget] = {}
        self._loaders: list[Callable[[], None]] = []
        ctx.settings_changed.connect(self._on_settings_changed)

    def _on_settings_changed(self, key: str) -> None:
        """别处改了设置：本表单有这个键就把控件刷回来（页面已销毁就什么都不做）。"""
        if key in self.widgets and shiboken6.isValid(self.parent):
            self.reload()

    # ---------- 基础 ----------
    def _set(self, key: str, value: Any, on_change: OnChange) -> None:
        if getattr(self.ctx.settings, key, None) == value:
            return
        setattr(self.ctx.settings, key, value)
        self.ctx.schedule_save()
        if on_change is not None:
            on_change(value)

    def add_row(self, text: str, item: QWidget | QLayout, stretch: bool = True,
                tip: Tip = "") -> QWidget:
        label = label_with_help(text, self.parent, tip)
        self.grid.addWidget(label, self.row, 0, Qt.AlignmentFlag.AlignVCenter)
        if isinstance(item, QLayout):
            holder = QWidget(self.parent)
            item.setContentsMargins(0, 0, 0, 0)
            holder.setLayout(item)
            item_widget: QWidget = holder
        else:
            item_widget = item
        if stretch:
            self.grid.addWidget(item_widget, self.row, 1)
        else:
            self.grid.addWidget(item_widget, self.row, 1, Qt.AlignmentFlag.AlignLeft)
        self.row += 1
        return label

    def add_full(self, widget: QWidget) -> None:
        self.grid.addWidget(widget, self.row, 0, 1, 2)
        self.row += 1

    def hint(self, text: str, more: str = "", **kw: object) -> QLabel:
        label = QLabel(tr(text, **kw), self.parent)
        label.setProperty("role", "hint")
        label.setWordWrap(True)
        self.add_full(with_help(label, more, self.parent, **kw) if more else label)
        return label

    def widgets_since(self, start: int) -> list[QWidget]:
        """从网格第 `start` 个条目起新加的控件（整组显示/隐藏用）。"""
        found: list[QWidget] = []
        for index in range(start, self.grid.count()):
            item = self.grid.itemAt(index)
            widget = item.widget() if item is not None else None
            if widget is not None:
                found.append(widget)
        return found

    def reload(self) -> None:
        for loader in self._loaders:
            loader()

    # ---------- 控件 ----------
    def check(self, key: str, text: str, on_change: OnChange = None,
              tip: Tip = "") -> ToggleSwitch:
        switch = ToggleSwitch(tr(text), self.parent)
        tip = tip or HELP_TIPS.get(text, "")
        if tip:
            holder = QWidget(self.parent)
            row = QHBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            row.addWidget(switch)
            row.addWidget(HelpDot(tip, holder))
            row.addStretch(1)
            self.add_full(holder)
        else:
            self.grid.addWidget(switch, self.row, 0, 1, 2, Qt.AlignmentFlag.AlignLeft)
            self.row += 1

        def load() -> None:
            switch.blockSignals(True)
            switch.setChecked(bool(getattr(self.ctx.settings, key)))
            switch.blockSignals(False)

        load()
        switch.toggled.connect(lambda on: self._set(key, bool(on), on_change))
        self._loaders.append(load)
        self.widgets[key] = switch
        return switch

    def spin(self, key: str, text: str | None, low: float, high: float, step: float = 1,
             on_change: OnChange = None, width: int = 110,
             decimals: int | None = None, unit: str = "", tip: Tip = "") -> SpinBox | DoubleSpinBox:
        current = getattr(self.ctx.settings, key)
        is_int = isinstance(current, int) and not isinstance(current, bool)
        box: SpinBox | DoubleSpinBox
        if is_int:
            box = SpinBox(self.parent)
            box.setRange(int(low), int(high))
            box.setSingleStep(int(step) or 1)
        else:
            box = DoubleSpinBox(self.parent)
            box.setDecimals(decimals if decimals is not None else _decimals_for(step))
            box.setRange(float(low), float(high))
            box.setSingleStep(float(step))
        box.setFixedWidth(width)
        if unit:                                    # 框里带单位，一眼看出这个数是什么
            box.setSuffix(" " + (unit if unit.isascii() else tr(unit)))

        def load() -> None:
            box.blockSignals(True)
            value = getattr(self.ctx.settings, key)
            if isinstance(box, SpinBox):
                box.setValue(int(value or 0))
            else:
                box.setValue(float(value or 0))
            box.blockSignals(False)

        load()
        # 输入框里改到一半不算：失焦或回车（editingFinished）才写回，箭头/滚轮直接写
        if is_int:
            box.valueChanged.connect(lambda v: self._set(key, int(v), on_change))
        else:
            box.valueChanged.connect(lambda v: self._set(key, float(v), on_change))
        box.setKeyboardTracking(False)
        self._loaders.append(load)
        self.widgets[key] = box
        if text is not None:
            self.add_row(text, box, stretch=False, tip=tip)
        return box

    def transparency(self, key: str, text: str, on_change: OnChange = None) -> SpinBox:
        """存的是不透明度（0–1），界面上按「透明度 %」填。"""
        box = SpinBox(self.parent)
        box.setRange(0, 100)
        box.setSingleStep(5)
        box.setSuffix(" %")
        box.setFixedWidth(110)
        box.setKeyboardTracking(False)

        def load() -> None:
            box.blockSignals(True)
            box.setValue(round((1 - float(getattr(self.ctx.settings, key))) * 100))
            box.blockSignals(False)

        load()
        box.valueChanged.connect(
            lambda v: self._set(key, round(1 - v / 100, 2), on_change))
        self._loaders.append(load)
        self.widgets[key] = box
        self.add_row(text, box, stretch=False)
        return box

    def slider(self, key: str, text: str, low: float, high: float, step: float,
               show: Callable[[float], str], width: int = 240,
               on_change: OnChange = None) -> Slider:
        """小数设置项的滑块；右边跟着当前值。"""
        bar = Slider(self.parent)
        bar.setRange(0, round((high - low) / step))
        bar.setFixedWidth(width)
        value_label = QLabel("", self.parent)
        value_label.setMinimumWidth(48)

        def value_at(position: int) -> float:
            return round(low + position * step, 4)

        def load() -> None:
            current = float(getattr(self.ctx.settings, key))
            bar.blockSignals(True)
            bar.setValue(round((current - low) / step))
            bar.blockSignals(False)
            value_label.setText(show(current))

        def moved(position: int) -> None:
            value_label.setText(show(value_at(position)))
            self._set(key, value_at(position), on_change)

        load()
        bar.valueChanged.connect(moved)
        self._loaders.append(load)
        self.widgets[key] = bar
        self.add_row(text, hbox(bar, value_label, -1))
        return bar

    def combo(self, key: str, text: str | None, options: Sequence[tuple[Any, str]],
              on_change: OnChange = None, translate: bool = True,
              width: int | None = None, search: bool = False) -> Combo:
        """`options`：[(存进设置的值, 中文文案), ...]。`search`：清单长，展开后能打字筛。"""
        box = SearchCombo(self.parent) if search else Combo(self.parent)
        for value, label in options:
            box.addItem(tr(label) if translate else label, value)
        if width:
            box.setMinimumWidth(width)

        def load() -> None:
            box.blockSignals(True)
            index = box.findData(getattr(self.ctx.settings, key))
            box.setCurrentIndex(max(0, index))
            box.blockSignals(False)

        load()
        box.currentIndexChanged.connect(
            lambda i: self._set(key, box.itemData(i), on_change) if i >= 0 else None)
        self._loaders.append(load)
        self.widgets[key] = box
        if text is not None:
            self.add_row(text, box, stretch=width is None)
        return box

    def color(self, key: str, text: str, on_change: OnChange = None) -> QPushButton:
        """颜色按钮：按钮上就是当前颜色，点开系统取色框。"""
        button = QPushButton(self.parent)
        button.setFixedWidth(110)
        button.setCursor(Qt.CursorShape.PointingHandCursor)

        def load() -> None:
            value = str(getattr(self.ctx.settings, key))
            ink = "#000000" if QColor(value).lightness() > 140 else "#ffffff"
            button.setText(value.upper())
            button.setStyleSheet(f"QPushButton {{ background: {value}; color: {ink};"
                                 f" border: 1px solid rgba(128, 128, 128, 140); }}")

        def pick() -> None:
            before = str(getattr(self.ctx.settings, key))
            dialog = QColorDialog(QColor(before), button.window())
            dialog.setWindowTitle(tr(text))

            def live(color: QColor) -> None:           # 取色框里一挑就生效，不用等点确定
                if color.isValid():
                    self._set(key, color.name(), on_change)
                    load()

            dialog.currentColorChanged.connect(live)
            if dialog.exec() != QColorDialog.DialogCode.Accepted:
                self._set(key, before, on_change)      # 取消：退回原来的颜色
            load()

        load()
        button.clicked.connect(lambda _c=False: pick())
        self._loaders.append(load)
        self.widgets[key] = button
        self.add_row(text, button, stretch=False)
        return button

    def entry(self, key: str, text: str | None, password: bool = False,
              on_change: OnChange = None, width: int | None = None) -> QLineEdit:
        edit = QLineEdit(self.parent)
        if password:
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            edit.setProperty("role", "secret")
        if width:
            edit.setFixedWidth(width)

        def load() -> None:
            edit.blockSignals(True)
            edit.setText(str(getattr(self.ctx.settings, key) or ""))
            edit.blockSignals(False)

        load()
        edit.textChanged.connect(lambda v: self._set(key, str(v), on_change))
        self._loaders.append(load)
        self.widgets[key] = edit
        if text is not None:
            self.add_row(text, edit, stretch=width is None)
        return edit

    def text_area(self, key: str, text: str | None, rows: int = 3,
                  on_change: OnChange = None) -> QPlainTextEdit:
        edit = QPlainTextEdit(self.parent)
        edit.setTabChangesFocus(True)
        line = edit.fontMetrics().lineSpacing()
        edit.setFixedHeight(line * rows + 20)
        edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        def load() -> None:
            edit.blockSignals(True)
            edit.setPlainText(str(getattr(self.ctx.settings, key) or ""))
            edit.blockSignals(False)

        load()
        edit.textChanged.connect(
            lambda: self._set(key, edit.toPlainText().strip(), on_change))
        self._loaders.append(load)
        self.widgets[key] = edit
        if text is not None:
            label = label_with_help(text, self.parent)
            self.add_full(label)
            self.add_full(edit)
        return edit


def _decimals_for(step: float) -> int:
    text = f"{step:.6f}".rstrip("0")
    return max(1, len(text.split(".")[1])) if "." in text else 0


def hbox(*items: QWidget | int, spacing: int = 8) -> QHBoxLayout:
    """一行横排：整数表示一段固定间距，-1 表示弹簧。"""
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(spacing)
    for item in items:
        if isinstance(item, int):
            if item < 0:
                row.addStretch(1)
            else:
                row.addSpacing(item)
        else:
            if isinstance(item, QAbstractButton):    # 按钮保持本来的宽度，不跟着行拉长
                item.setSizePolicy(QSizePolicy.Policy.Maximum, item.sizePolicy().verticalPolicy())
            row.addWidget(item)
    return row
