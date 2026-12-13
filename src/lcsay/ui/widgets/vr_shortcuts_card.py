"""VR 页的「VR 快捷键区域」卡片：三维视图 + 快捷键清单 + 选中那一条的设置。

改过之后整套存进 `settings.vr_shortcuts`；没动过时按旧开关算（`shortcuts.defaults`）。
"""

from __future__ import annotations

import uuid
from dataclasses import replace

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...vr import shortcuts
from ...vr.shortcuts import Shortcut
from ..context import AppContext
from ..forms import Card, hbox
from ..history.common import icon_button
from .controls import Combo, DoubleSpinBox
from .zone_view import MOVE, ROTATE, SCALE, ZoneView

LIVE_MS = 100
HAND_NAMES = ("left", "right")


def _label(table, key: str) -> str:
    return next((tr(text) for value, text in table if value == key), key)


def place_name(item: Shortcut) -> str:
    """这个判定区在哪儿：对上预设就报预设名。"""
    if not item.zoned:
        return tr("身前任意处")
    for name, pos, mirror, anchor in shortcuts.PRESETS:
        if (mirror, anchor) == (item.mirror, item.anchor) and all(
                abs(a - b) < 0.005 for a, b in zip(pos, item.pos, strict=True)):
            return tr(name)
    return tr("自定义位置")


def gesture_name(item: Shortcut) -> str:
    text = _label(shortcuts.GESTURES, item.gesture)
    if item.gesture in shortcuts.NO_BUTTON:
        return text
    return f"{_label(shortcuts.BUTTONS, item.button)} · {text}"


class VrShortcutsCard(Card):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__("VR 快捷键区域",
                         "把手柄放进某个位置、做某个动作，就触发一个功能。位置、大小和做法都能改。",
                         parent=parent)
        self.ctx = ctx
        self.selected = ""
        self._filling = False
        column = QVBoxLayout()
        column.setSpacing(10)
        self.grid.addLayout(column, 0, 0, 1, 2)

        self.view = ZoneView(self)
        self.view.labels = lambda s: _label(shortcuts.ACTIONS, s.action)
        self.view.picked.connect(self.select)
        self.view.edited.connect(self._dragged)
        self.view.committed.connect(self._commit)
        column.addLayout(self._toolbar())
        column.addWidget(self.view)
        hint = QLabel(tr("拖箭头移动、拖圆环旋转、拖方块缩放（按住 Ctrl 对齐网格）；空白处拖动转视角，点一下视图后能用滚轮缩放，W / E / R 切换工具。"), self)  # noqa: E501
        hint.setProperty("role", "hint")
        hint.setWordWrap(True)
        column.addWidget(hint)

        self.rows = QVBoxLayout()
        self.rows.setSpacing(4)
        column.addLayout(self.rows)
        add = QPushButton(tr("添加快捷键"), self)
        add.clicked.connect(lambda _c=False: self.add())
        reset = QPushButton(tr("恢复默认"), self)
        reset.setProperty("kind", "ghost")
        reset.clicked.connect(lambda _c=False: self.reset())
        column.addLayout(hbox(add, reset, -1))
        self.warning = QLabel(self)
        self.warning.setProperty("role", "warning")
        self.warning.setWordWrap(True)
        column.addWidget(self.warning)
        column.addWidget(self._inspector())
        note = QLabel(tr("游戏同样会收到这些按键。自己改过 SteamVR 按键绑定的话，要在那里给新增的握把、A / B 等动作绑上键。"), self)  # noqa: E501
        note.setProperty("role", "hint")
        note.setWordWrap(True)
        column.addWidget(note)

        self._live = QTimer(self)
        self._live.setInterval(LIVE_MS)
        self._live.timeout.connect(self._poll_hands)
        self.reload()
        if self.items:
            self.select(self.items[0].id)

    # ---------- 搭界面 ----------
    def _toolbar(self) -> QHBoxLayout:
        bar = QFrame(self)
        bar.setProperty("role", "segment")
        inner = QHBoxLayout(bar)
        inner.setContentsMargins(3, 3, 3, 3)
        inner.setSpacing(2)
        self.tools = QButtonGroup(self)
        self.tool_buttons: dict[str, QPushButton] = {}
        for tool, text in ((MOVE, "移动"), (ROTATE, "旋转"), (SCALE, "缩放")):
            button = QPushButton(tr(text), bar)
            button.setProperty("kind", "segment")
            button.setCheckable(True)
            button.setChecked(tool == MOVE)
            button.clicked.connect(lambda _c=False, t=tool: self.view.set_tool(t))
            self.tools.addButton(button)
            self.tool_buttons[tool] = button
            inner.addWidget(button)
        views = []
        for name, text in (("free", "透视"), ("back", "从背后"), ("front", "正面"),
                           ("side", "侧面"), ("top", "俯视")):
            button = QPushButton(tr(text), self)
            button.setProperty("kind", "ghost")
            button.clicked.connect(lambda _c=False, n=name: self.view.set_view(n))
            views.append(button)
        return hbox(bar, -1, *views)

    def _inspector(self) -> QWidget:
        box = self.inspector = QWidget(self)
        grid = QGridLayout(box)
        grid.setContentsMargins(0, 4, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        self.combos: dict[str, Combo] = {}
        self.titles: dict[str, QLabel] = {}

        def title(key: str, text: str, row: int, column: int) -> None:
            label = self.titles[key] = QLabel(tr(text), box)
            grid.addWidget(label, row, column)

        for key, text, table, row, column in (
                ("action", "功能", shortcuts.ACTIONS, 0, 0),
                ("gesture", "做法", shortcuts.GESTURES, 0, 2),
                ("button", "按键", shortcuts.BUTTONS, 1, 0),
                ("hand", "哪只手", shortcuts.HANDS, 1, 2),
                ("preset", "位置", None, 2, 0),
                ("anchor", "跟随", shortcuts.ANCHORS, 2, 2),
                ("shape", "形状", shortcuts.SHAPES, 3, 0),
                ("direction", "滑动方向", shortcuts.DIRECTIONS, 8, 0)):
            combo = self.combos[key] = Combo(box)
            if table is None:
                combo.addItem(tr("自定义位置"), -1)
                for index, preset in enumerate(shortcuts.PRESETS):
                    combo.addItem(tr(preset[0]), index)
            else:
                for value, label in table:
                    combo.addItem(tr(label), value)
            combo.activated.connect(lambda _i, k=key: self._chosen(k))
            title(key, text, row, column)
            grid.addWidget(combo, row, column + 1)

        self.mirror = QCheckBox(tr("左右对称（两边都能触发）"), box)
        self.mirror.clicked.connect(lambda on: self._change(mirror=bool(on)))
        grid.addWidget(self.mirror, 3, 2, 1, 2)

        self.spins: dict[str, list[DoubleSpinBox]] = {}
        for row, (key, text, names, low, high, step, suffix) in enumerate((
                ("pos", "位置偏移", ("左右 X", "上下 Y", "前后 Z"), -shortcuts.POS_LIMIT,
                 shortcuts.POS_LIMIT, 0.01, " m"),
                ("size", "大小（半径）", ("宽", "高度", "深"), shortcuts.SIZE_MIN,
                 shortcuts.SIZE_MAX, 0.01, " m"),
                ("rot", "旋转", ("俯仰 X", "水平 Y", "侧倾 Z"), -180.0, 180.0, 5.0, "°")), 4):
            title(key, text, row, 0)
            line = QHBoxLayout()
            line.setSpacing(6)
            self.spins[key] = []
            for index, name in enumerate(names):
                spin = DoubleSpinBox(box)
                spin.setRange(low, high)
                spin.setSingleStep(step)
                spin.setDecimals(0 if key == "rot" else 2)
                spin.setPrefix(f"{tr(name)}  ")
                spin.setSuffix(suffix)
                spin.valueChanged.connect(lambda v, k=key, i=index: self._spun(k, i, v))
                line.addWidget(spin, 1)
                self.spins[key].append(spin)
            grid.addLayout(line, row, 1, 1, 3)

        self.hold = DoubleSpinBox(box)
        self.hold.setRange(0.2, 3.0)
        self.hold.setSingleStep(0.1)
        self.hold.setDecimals(1)
        self.hold.setSuffix(tr(" 秒"))
        self.hold.valueChanged.connect(
            lambda v: None if self._filling else self._change(hold_s=float(v)))
        title("hold", "时间阈值", 7, 0)
        grid.addWidget(self.hold, 7, 1)

        self.reach = DoubleSpinBox(box)
        self.reach.setRange(0.05, 0.8)
        self.reach.setSingleStep(0.05)
        self.reach.setDecimals(2)
        self.reach.setSuffix(" m")
        self.reach.valueChanged.connect(
            lambda v: None if self._filling else self._change(distance=float(v)))
        title("reach", "距离阈值", 7, 2)
        grid.addWidget(self.reach, 7, 3)
        return box

    # ---------- 数据 ----------
    @property
    def items(self) -> list[Shortcut]:
        return shortcuts.resolve(self.ctx.settings)

    def current(self) -> Shortcut | None:
        return next((s for s in self.items if s.id == self.selected), None)

    def _store(self, items: list[Shortcut]) -> None:
        self.ctx.settings.vr_shortcuts = [s.to_dict() for s in items]
        self.ctx.schedule_save()

    def _change(self, **fields) -> None:
        item = self.current()
        if item is None:
            return
        data = replace(item, **fields).to_dict()
        if "gesture" in fields:                     # 换了做法：阈值回到它的默认
            chosen = fields["gesture"]
            data["hold_s"] = shortcuts.TIMED.get(chosen, data["hold_s"])
            data["distance"] = shortcuts.DISTANCED.get(chosen, data["distance"])
        cleaned = shortcuts.clean(data)            # 功能和手势不搭的在这儿纠正
        assert cleaned is not None
        self._store([cleaned if s.id == item.id else s for s in self.items])
        self.reload()

    def _chosen(self, key: str) -> None:
        value = self.combos[key].currentData()
        if key != "preset":
            self._change(**{key: value})
        elif value >= 0:
            _name, pos, mirror, anchor = shortcuts.PRESETS[value]
            self._change(pos=pos, mirror=mirror, anchor=anchor, rot=(0.0, 0.0, 0.0))

    def _spun(self, key: str, index: int, value: float) -> None:
        item = self.current()
        if item is None or self._filling:
            return
        values = list(getattr(item, key))
        values[index] = float(value)
        self._change(**{key: (values[0], values[1], values[2])})

    def _dragged(self, item: Shortcut) -> None:
        """三维视图里拖着：数值跟着走，松手才重建清单。"""
        self._store([item if s.id == item.id else s for s in self.items])
        self._fill(item)

    def _commit(self) -> None:
        self.reload()

    def add(self) -> None:
        item = Shortcut(uuid.uuid4().hex[:8], "speaker", pos=(0.0, -0.35, 0.12),
                        size=(0.14, 0.14, 0.14), anchor="body")
        self._store([*self.items, item])
        self.selected = item.id
        self.reload()

    def remove(self, key: str) -> None:
        self._store([s for s in self.items if s.id != key])
        self.reload()

    def reset(self) -> None:
        self.ctx.settings.vr_shortcuts = None
        self.ctx.schedule_save()
        self.reload()

    def toggle(self, key: str, on: bool) -> None:
        self._store([replace(s, enabled=on) if s.id == key else s for s in self.items])
        self.reload()

    def select(self, key: str) -> None:
        self.selected = key
        for button in self.tool_buttons.values():
            button.setChecked(False)
        self.tool_buttons[self.view.tool].setChecked(True)
        self.reload()

    # ---------- 刷新 ----------
    def reload(self) -> None:
        items = self.items
        if not any(s.id == self.selected for s in items):
            self.selected = items[0].id if items else ""
        self.view.show_items(items, self.selected)
        while self.rows.count():
            entry = self.rows.takeAt(0)
            widget = entry.widget() if entry is not None else None
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.row_buttons: dict[str, QPushButton] = {}
        for item in items:
            self.rows.addWidget(self._row(item))
        current = self.current()
        self.inspector.setVisible(current is not None)
        if current is not None:
            self._fill(current)
        clashes = shortcuts.conflicts(items)
        found = {s.id: s for s in items}
        self.warning.setText("\n".join(
            tr("「{a}」和「{b}」在同一个位置、同一个做法，只会触发其中一个。",
               a=_label(shortcuts.ACTIONS, found[a].action),
               b=_label(shortcuts.ACTIONS, found[b].action)) for a, b in clashes))
        self.warning.setVisible(bool(clashes))

    def _row(self, item: Shortcut) -> QWidget:
        row = QWidget(self)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        check = QCheckBox(row)
        check.setChecked(item.enabled)
        check.setToolTip(tr("启用"))
        check.setAccessibleName(tr("启用"))
        check.clicked.connect(lambda on, k=item.id: self.toggle(k, bool(on)))
        parts = [_label(shortcuts.ACTIONS, item.action), gesture_name(item), place_name(item)]
        button = QPushButton("    ".join(parts), row)
        button.setProperty("kind", "chip")
        button.setCheckable(True)
        button.setChecked(item.id == self.selected)
        button.setMinimumWidth(160)         # 译文长（德语）时宁可裁掉尾巴，别把页面撑宽
        button.setToolTip("    ".join(parts))
        button.clicked.connect(lambda _c=False, k=item.id: self.select(k))
        drop = icon_button("trash", tr("删除"), row)
        drop.clicked.connect(lambda _c=False, k=item.id: self.remove(k))
        layout.addWidget(check)
        layout.addWidget(button, 1, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(drop)
        self.row_buttons[item.id] = button
        return row

    def _fill(self, item: Shortcut) -> None:
        self._filling = True
        preset = next((i for i, (_n, pos, mirror, anchor) in enumerate(shortcuts.PRESETS)
                       if (mirror, anchor) == (item.mirror, item.anchor)
                       and all(abs(a - b) < 0.005 for a, b in zip(pos, item.pos, strict=True))),
                      -1)
        for key, combo in self.combos.items():
            value = preset if key == "preset" else getattr(item, key)
            combo.setCurrentIndex(combo.findData(value))
        # 只对某个功能有意义的做法，别的功能下面点不了
        model = self.combos["gesture"].model()
        assert isinstance(model, QStandardItemModel)
        for index, (value, _text) in enumerate(shortcuts.GESTURES):
            allowed = shortcuts.GESTURE_ONLY.get(value, item.action) == item.action
            model.item(index).setEnabled(allowed)
        self.mirror.setChecked(item.mirror)
        for key, spins in self.spins.items():
            for spin, value in zip(spins, getattr(item, key), strict=True):
                if not spin.hasFocus() or abs(spin.value() - value) > 0.005:
                    spin.setValue(value)
        self.hold.setValue(item.hold_s)
        self.reach.setValue(item.distance)
        self._filling = False
        zoned_keys = ("preset", "anchor", "shape", "pos", "size", "rot")
        for key in zoned_keys:
            self.titles[key].setVisible(item.zoned)
            for widget in ([self.combos[key]] if key in self.combos else self.spins[key]):
                widget.setVisible(item.zoned)
        self.titles["hand"].setVisible(item.zoned and item.gesture != "both")
        self.combos["hand"].setVisible(item.zoned and item.gesture != "both")
        self.mirror.setVisible(item.zoned)
        keyed = item.gesture not in shortcuts.NO_BUTTON
        self.titles["button"].setVisible(keyed)
        self.combos["button"].setVisible(keyed)
        self.titles["hold"].setVisible(item.gesture in shortcuts.TIMED)
        self.hold.setVisible(item.gesture in shortcuts.TIMED)
        self.titles["reach"].setVisible(item.gesture in shortcuts.DISTANCED)
        self.reach.setVisible(item.gesture in shortcuts.DISTANCED)
        self.titles["direction"].setVisible(item.gesture == "swipe")
        self.combos["direction"].setVisible(item.gesture == "swipe")

    # ---------- 实时手柄 ----------
    def showEvent(self, event) -> None:
        self._live.start()
        self.reload()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._live.stop()
        super().hideEvent(event)

    def _poll_hands(self) -> None:
        """连着 VR 时在视图里画出两只手柄的实际位置。"""
        backend = getattr(self.ctx.vr, "backend", None)
        found: dict[str, shortcuts.Vec3] = {}
        if backend is not None:
            try:
                hmd, hands = backend.poses()
            except Exception:                   # noqa: BLE001 - 断开由控制器处理
                hmd, hands = None, {}
            if hmd is not None:
                current = self.current()
                anchor = current.anchor if current is not None else "head"
                found = {hand: shortcuts.local_point(hmd, hands[hand], anchor)
                         for hand in HAND_NAMES if hands.get(hand) is not None}
        if found != self.view.hands:
            self.view.hands = found
            self.view.update()
