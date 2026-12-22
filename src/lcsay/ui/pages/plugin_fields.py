"""插件配置表单里的一行：按 plugin.json 里写的 type 建控件，改了就回调存盘。

type：text / list / bool / choice / number / slider / password / multiline / file / folder /
hotkey，以及只是一行小标题的 section。写法见 docs/plugins.md。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QWidget,
)

from ...i18n import tr
from ..forms import Card
from ..icons import icon
from ..widgets.controls import Combo, DoubleSpinBox, HelpDot, Slider, SpinBox, ToggleSwitch

#: (控件类型, {键: 新值})
Changed = Callable[[str, dict], Any]


def _number(value: Any, fallback: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


class _TextArea(QPlainTextEdit):
    """多行文本：离开输入框时才算改完。"""

    def __init__(self, text: str, done: Callable[[str], Any], parent: QWidget) -> None:
        super().__init__(text, parent)
        self._saved, self._done = text, done
        self.setFixedHeight(90)
        self.setTabChangesFocus(True)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        text = self.toPlainText()
        if text != self._saved:
            self._saved = text
            self._done(text)


def _row(parent: QWidget, *widgets: tuple[QWidget, int]) -> QWidget:
    holder = QWidget(parent)
    line = QHBoxLayout(holder)
    line.setContentsMargins(0, 0, 0, 0)
    line.setSpacing(8)
    for widget, stretch in widgets:
        line.addWidget(widget, stretch)
    return holder


def _choice(card: Card, field: dict, current: Any, save: Callable[[Any], Any]) -> QWidget:
    combo = Combo(card)
    for value, text in field.get("choices") or []:
        combo.addItem(tr(str(text)), value)
    combo.setCurrentIndex(max(0, combo.findData(current)))
    combo.currentIndexChanged.connect(lambda _i: save(combo.currentData()))
    return combo


def _bool(card: Card, _field: dict, current: Any, save: Callable[[Any], Any]) -> QWidget:
    switch = ToggleSwitch("", card)
    switch.setChecked(bool(current))
    switch.toggled.connect(lambda on: save(bool(on)))
    return switch


def _limits(field: dict) -> tuple[float, float, float, bool]:
    """(最小, 最大, 步长, 是不是整数)"""
    low, high = _number(field.get("min"), 0), _number(field.get("max"), 100)
    step = abs(_number(field.get("step"), 1)) or 1.0
    return low, max(low, high), step, all(x == int(x) for x in (low, high, step))


def _decimals(step: float) -> int:
    text = f"{step:.6f}".rstrip("0")
    return max(1, len(text.partition(".")[2]))


def _spin(card: Card, field: dict, current: Any, save: Callable[[Any], Any]) -> QWidget:
    low, high, step, whole = _limits(field)
    value = _number(current, low)
    spin: SpinBox | DoubleSpinBox
    if whole:
        spin = SpinBox(card)
        spin.setRange(int(low), int(high))
        spin.setSingleStep(int(step))
        spin.setValue(round(value))
    else:
        spin = DoubleSpinBox(card)
        spin.setDecimals(_decimals(step))
        spin.setRange(low, high)
        spin.setSingleStep(step)
        spin.setValue(value)
    spin.setKeyboardTracking(False)              # 打字打到一半不算
    spin.setSuffix(str(field.get("suffix") or ""))
    spin.valueChanged.connect(save)
    return spin


def _slider(card: Card, field: dict, current: Any, save: Callable[[Any], Any]) -> QWidget:
    low, high, step, whole = _limits(field)
    suffix = str(field.get("suffix") or "")
    slider = Slider(card)
    slider.setOrientation(Qt.Orientation.Horizontal)
    slider.setRange(0, max(0, round((high - low) / step)))
    slider.setValue(round((_number(current, low) - low) / step))
    shown = QLabel(card)
    shown.setMinimumWidth(48)

    def value() -> float | int:
        got = min(high, low + slider.value() * step)
        return round(got) if whole else round(got, _decimals(step))

    def moved() -> None:
        shown.setText(f"{value()}{suffix}")
        if not slider.isSliderDown():            # 拖着的时候只换数字，松手才存
            save(value())

    shown.setText(f"{value()}{suffix}")
    slider.valueChanged.connect(lambda _v: moved())
    slider.sliderReleased.connect(lambda: save(value()))
    return _row(card, (slider, 1), (shown, 0))


def _path(card: Card, field: dict, current: Any, save: Callable[[Any], Any]) -> QWidget:
    edit = QLineEdit(str(current), card)
    edit.editingFinished.connect(lambda: save(edit.text().strip()))
    browse = QPushButton(tr("选择…"), card)

    def pick() -> None:
        if field.get("type") == "folder":
            path = QFileDialog.getExistingDirectory(card, "", edit.text())
        else:
            path = QFileDialog.getOpenFileName(card, "", edit.text(),
                                               str(field.get("filter") or ""))[0]
        if path:
            edit.setText(path)
            save(path)

    browse.clicked.connect(pick)
    return _row(card, (edit, 1), (browse, 0))


def _hotkey(card: Card, _field: dict, current: Any, save: Callable[[Any], Any]) -> QWidget:
    from .sounds import HotkeyButton

    button = HotkeyButton(str(current), card)
    button.setToolTip(tr("按组合键。Esc 取消，Delete 清空。"))
    button.on_change = save
    return button


def _text(card: Card, field: dict, current: Any, save: Callable[[Any], Any]) -> QWidget:
    kind = field.get("type")
    if kind == "multiline":
        return _TextArea(str(current), save, card)
    edit = QLineEdit(card)
    edit.setText(", ".join(map(str, current)) if isinstance(current, list) else str(current))
    edit.setPlaceholderText(tr(str(field.get("placeholder") or "")))

    def done() -> None:
        text = edit.text().strip()
        save([x.strip() for x in re.split(r"[,，、;；\n]", text) if x.strip()]
             if kind == "list" else text)

    edit.editingFinished.connect(done)
    return _secret(card, edit) if kind == "password" else edit


def _secret(card: Card, edit: QLineEdit) -> QWidget:
    """密钥：默认盖住，框里最右边的眼睛切换看不看得见；旁边可以复制。"""
    edit.setEchoMode(QLineEdit.EchoMode.Password)
    edit.setProperty("role", "secret")
    muted = "#8b95a5"                                   # 深浅两套主题上都看得清
    eye = edit.addAction(icon("eye", muted), QLineEdit.ActionPosition.TrailingPosition)
    eye.setToolTip(tr("显示 / 隐藏"))

    def toggle() -> None:
        hidden = edit.echoMode() == QLineEdit.EchoMode.Password
        edit.setEchoMode(QLineEdit.EchoMode.Normal if hidden else QLineEdit.EchoMode.Password)
        eye.setIcon(icon("eye_off" if hidden else "eye", muted))

    eye.triggered.connect(lambda _checked=False: toggle())
    copy = QPushButton(tr("复制"), card)
    copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(edit.text()))
    return _row(card, (edit, 1), (copy, 0))


_BUILDERS: dict[str, Callable[[Card, dict, Any, Callable[[Any], Any]], QWidget]] = {
    "choice": _choice, "bool": _bool, "number": _spin, "slider": _slider,
    "file": _path, "folder": _path, "hotkey": _hotkey,
}


def build_field(card: Card, row: int, field: dict, values: dict,
                changed: Changed) -> tuple[QWidget, QWidget]:
    """加一行，返回 (标签, 控件) 给 show_if 用；小标题两个是同一个。不认识的 type 当单行文本。"""
    kind = str(field.get("type") or "text")
    key = str(field.get("key") or "")
    label = QLabel(tr(str(field.get("label") or key)), card)
    if kind == "section":
        label.setProperty("role", "h3")
        card.grid.addWidget(label, row, 0, 1, 2)
        return label, label
    widget = _BUILDERS.get(kind, _text)(
        card, field, values.get(key, field.get("default", "")),
        lambda value: changed(kind, {key: value}))
    title: QWidget = label
    if field.get("help"):
        title = _row(card, (label, 0), (HelpDot(str(field["help"]), card), 0), (QWidget(card), 1))
    card.grid.addWidget(title, row, 0)
    card.grid.addWidget(widget, row, 1)
    return title, widget
