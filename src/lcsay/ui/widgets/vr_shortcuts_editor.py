"""VR 快捷键的编辑窗口：左边是戴头显的三维小人，右边是清单和选中那一条的设置。

一条快捷键分三段说清楚：做什么（功能）、怎么按（按键与做法）、在哪里（判定区）。
平时是单独的窗口；主窗口正搬在 VR 里时做成盖住主窗口的子控件，头显里也看得到。
改的是一份草稿：点「保存」才整套写进 `settings.vr_shortcuts`，「取消」、Esc、关窗口都丢掉。
没动过时按旧开关算（`shortcuts.defaults`）。
"""

from __future__ import annotations

import html
import uuid
from dataclasses import replace

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QKeyEvent, QStandardItemModel
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...vr import shortcuts
from ...vr.shortcuts import Shortcut
from ..context import AppContext
from ..forms import Card, hbox
from .controls import Combo, DoubleSpinBox, HelpDot, ToggleSwitch
from .shortcut_row import ShortcutRow, color_of, ranks
from .zone_view import ZoneView

LIVE_MS = 100
HAND_NAMES = ("left", "right")
LIST_WIDTH = 290                        # 左边清单
SIDE_WIDTH = 370                        # 右边设置
WINDOW_SIZE = (1320, 840)
ORDER_HINT = "编号就是优先级：几个判定区叠在一起、按键又一样时，排在前面的触发。按住一行上下拖可以改顺序。"  # noqa: E501


def _label(table, key: str) -> str:
    return next((tr(text) for value, text in table if value == key), key)


def place_name(item: Shortcut) -> str:
    """这个判定区在哪儿：对上预设就报预设名。"""
    if item.gesture == "flip":
        return tr("手腕朝向脸")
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


def conflict_text(items: list[Shortcut]) -> str:
    """同一个位置、同一个做法的两条：说清楚是哪两条。"""
    found = {s.id: s for s in items}
    return "\n".join(
        tr("「{a}」和「{b}」位置和做法一样，只会触发排在前面的那个。",
           a=_label(shortcuts.ACTIONS, found[a].action),
           b=_label(shortcuts.ACTIONS, found[b].action))
        for a, b in shortcuts.conflicts(items))


def _scroll(body: QWidget, parent: QWidget) -> QScrollArea:
    area = QScrollArea(parent)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setStyleSheet("QScrollArea { background: transparent; }")
    area.viewport().setAutoFillBackground(False)
    body.setObjectName("scrollBody")
    body.setStyleSheet("#scrollBody { background: transparent; }")
    area.setWidget(body)
    return area


class VrShortcutsEditor(QFrame):
    #: 保存了（VR 页的摘要跟着刷新）
    changed = Signal()
    closed = Signal()
    view: ZoneView

    def __init__(self, ctx: AppContext, owner: QWidget) -> None:
        self.hosted = bool(owner.property("mirrored"))
        flags = Qt.WindowType.Widget if self.hosted else Qt.WindowType.Window
        super().__init__(owner, flags)
        self.ctx = ctx
        self.owner = owner
        self.selected = ""
        self._filling = False
        stored = ctx.settings.vr_shortcuts
        self._draft: list | None = None if stored is None else list(stored)
        self.setObjectName("shortcutEditor")
        self.setWindowTitle(tr("编辑 VR 快捷键"))
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        columns = QHBoxLayout(self)
        columns.setContentsMargins(14, 14, 14, 14)
        columns.setSpacing(14)
        columns.addWidget(self._list())
        columns.addLayout(self._stage(), 1)
        columns.addWidget(self._side())
        owner.installEventFilter(self)

        self._live = QTimer(self)
        self._live.setInterval(LIVE_MS)
        self._live.timeout.connect(self._poll_hands)
        self.reload()
        if self.items:
            self.select(self.items[0].id)

    # ---------- 左边：三维视图 ----------
    def _stage(self) -> QVBoxLayout:
        column = QVBoxLayout()
        self.view = ZoneView(self)
        self.view.labels = lambda s: _label(shortcuts.ACTIONS, s.action)
        self.view.picked.connect(self.select)
        self.view.edited.connect(self._dragged)
        self.view.committed.connect(self._commit)
        self.view.setMinimumHeight(320)
        self.view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        column.addWidget(self.view, 1)
        return column

    # ---------- 左边：清单 ----------
    def _list(self) -> QWidget:
        panel = QWidget(self)
        panel.setFixedWidth(LIST_WIDTH)
        column = QVBoxLayout(panel)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        head = QLabel(tr("快捷键清单"), panel)
        head.setProperty("role", "h2")
        column.addLayout(hbox(head, HelpDot(ORDER_HINT, panel), -1))
        body = QWidget()
        stack = QVBoxLayout(body)                       # 清单，按钮紧跟在它下面
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(10)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(2)
        stack.addLayout(self.rows)
        column.addWidget(_scroll(body, panel), 1)
        self.marker = QFrame(body)                      # 拖动时指示插到哪儿
        self.marker.setObjectName("dropMarker")
        self.marker.hide()
        self.off_toggle = QPushButton(body)             # 停用的那一组：点一下展开
        self.off_toggle.setProperty("kind", "ghost")
        self.off_toggle.clicked.connect(lambda _c=False: self._fold())
        self.show_off = False
        add = QPushButton(tr("添加快捷键"), body)
        add.clicked.connect(lambda _c=False: self.add())
        reset = QPushButton(tr("恢复默认"), body)
        reset.setProperty("kind", "ghost")
        reset.clicked.connect(lambda _c=False: self.reset())
        stack.addLayout(hbox(add, reset, -1))
        self.warning = QLabel(body)
        self.warning.setProperty("role", "warning")
        self.warning.setWordWrap(True)
        stack.addWidget(self.warning)
        stack.addStretch(1)
        return panel

    def _fold(self) -> None:
        self.show_off = not self.show_off
        self.reload()

    # ---------- 右边：选中那一条的设置 ----------
    def _side(self) -> QWidget:
        side = QWidget(self)
        side.setFixedWidth(SIDE_WIDTH)
        column = QVBoxLayout(side)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        self.heading = QLabel(side)
        self.heading.setProperty("role", "h2")
        column.addWidget(self.heading)
        column.addWidget(_scroll(self._inspector(), side), 1)
        cancel = self.cancel_button = QPushButton(tr("取消"), side)
        cancel.clicked.connect(lambda _c=False: self.close())
        save = self.save_button = QPushButton(tr("保存"), side)
        save.setProperty("kind", "primary")
        save.clicked.connect(lambda _c=False: self.save())
        column.addLayout(hbox(-1, cancel, save))
        return side

    def _inspector(self) -> QWidget:
        box = self.inspector = QWidget()
        column = QVBoxLayout(box)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        self.what = Card("① 做什么", parent=box)
        self.how = Card("② 怎么按", parent=box)
        self.where = Card("③ 在哪里", parent=box)
        for card in (self.what, self.how, self.where):
            inner = card.layout()
            assert inner is not None
            inner.setContentsMargins(14, 10, 14, 12)    # 一栏里叠三段，收紧点
            column.addWidget(card)
        column.addStretch(1)
        self.combos: dict[str, Combo] = {}
        self.titles: dict[str, QLabel] = {}

        def title(card: Card, key: str, text: str, row: int) -> None:
            label = self.titles[key] = QLabel(tr(text), card)
            card.grid.addWidget(label, row, 0)

        def choice(card: Card, key: str, text: str, table, row: int) -> None:
            combo = self.combos[key] = Combo(card)
            if table is None:
                combo.addItem(tr("自定义位置"), -1)
                for index, preset in enumerate(shortcuts.PRESETS):
                    combo.addItem(tr(preset[0]), index)
            else:
                for value, label in table:
                    combo.addItem(tr(label), value)
            combo.activated.connect(lambda _i, k=key: self._chosen(k))
            title(card, key, text, row)
            card.grid.addWidget(combo, row, 1)

        choice(self.what, "action", "功能", shortcuts.ACTIONS, 0)

        choice(self.how, "gesture", "做法", shortcuts.GESTURES, 0)
        choice(self.how, "button", "按键", shortcuts.BUTTONS, 1)
        choice(self.how, "hand", "哪只手", shortcuts.HANDS, 2)
        choice(self.how, "direction", "滑动方向", shortcuts.DIRECTIONS, 3)

        def amount(key: str, text: str, row: int, low: float, high: float, step: float,
                   decimals: int, suffix: str, field: str) -> DoubleSpinBox:
            spin = DoubleSpinBox(self.how)
            spin.setRange(low, high)
            spin.setSingleStep(step)
            spin.setDecimals(decimals)
            spin.setSuffix(suffix)
            spin.valueChanged.connect(
                lambda v: None if self._filling else self._change(**{field: float(v)}))
            title(self.how, key, text, row)
            self.how.grid.addWidget(spin, row, 1)
            return spin

        self.hold = amount("hold", "时间阈值", 4, 0.2, 3.0, 0.1, 1, tr(" 秒"), "hold_s")
        self.reach = amount("reach", "距离阈值", 5, 0.05, 0.8, 0.05, 2, " m", "distance")

        choice(self.where, "preset", "位置", None, 0)
        choice(self.where, "anchor", "跟随", shortcuts.ANCHORS, 1)
        choice(self.where, "shape", "形状", shortcuts.SHAPES, 2)
        self.mirror = ToggleSwitch(tr("左右对称（两边都能触发）"), self.where)
        self.mirror.clicked.connect(lambda on: self._change(mirror=bool(on)))
        self.where.grid.addWidget(self.mirror, 3, 0, 1, 2)

        self.spins: dict[str, list[DoubleSpinBox]] = {}
        row = 4
        for key, text, names, low, high, step, suffix in (
                ("pos", "位置偏移", ("左右 X", "上下 Y", "前后 Z"), -shortcuts.POS_LIMIT,
                 shortcuts.POS_LIMIT, 0.01, " m"),
                ("size", "大小（半径）", ("宽", "高度", "深"), shortcuts.SIZE_MIN,
                 shortcuts.SIZE_MAX, 0.01, " m"),
                ("rot", "旋转", ("俯仰 X", "水平 Y", "侧倾 Z"), -180.0, 180.0, 5.0, "°")):
            label = self.titles[key] = QLabel(tr(text), self.where)
            self.where.grid.addWidget(label, row, 0, 1, 2)
            line = QHBoxLayout()
            line.setSpacing(6)
            self.spins[key] = []
            for index, (axis, name) in enumerate(zip("XYZ", names, strict=True)):
                spin = DoubleSpinBox(self.where)
                spin.setRange(low, high)
                spin.setSingleStep(step)
                spin.setDecimals(0 if key == "rot" else 2)
                spin.setPrefix(f"{axis}  ")
                spin.setSuffix(suffix)
                spin.setToolTip(tr(name))
                spin.setAccessibleName(tr(name))
                spin.setMinimumWidth(80)
                spin.valueChanged.connect(lambda v, k=key, i=index: self._spun(k, i, v))
                line.addWidget(spin, 1)
                self.spins[key].append(spin)
            self.where.grid.addLayout(line, row + 1, 0, 1, 2)
            row += 2
        return box

    # ---------- 数据 ----------
    @property
    def items(self) -> list[Shortcut]:
        if self._draft is None:
            return shortcuts.defaults(self.ctx.settings)
        return shortcuts.clean_list(self._draft)

    def current(self) -> Shortcut | None:
        return next((s for s in self.items if s.id == self.selected), None)

    def _store(self, items: list[Shortcut]) -> None:
        self._draft = [s.to_dict() for s in items]

    def save(self) -> None:
        self.ctx.settings.vr_shortcuts = self._draft
        self.ctx.schedule_save()
        self.changed.emit()
        self.close()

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
        self._draft = None
        self.reload()

    def toggle(self, key: str, on: bool) -> None:
        self._store([replace(s, enabled=on) if s.id == key else s for s in self.items])
        self.reload()

    def select(self, key: str) -> None:
        self.selected = key
        self.reload()

    # ---------- 刷新 ----------
    def reload(self) -> None:
        items = self.items
        # 能选中的只有清单里看得见的：停用组收着时，停用的不算
        visible = [s.id for s in sorted(items, key=lambda s: not s.enabled)
                   if s.enabled or self.show_off]
        if self.selected not in visible:
            self.selected = visible[0] if visible else ""
        self.view.show_items(items, self.selected)
        while self.rows.count():
            entry = self.rows.takeAt(0)
            widget = entry.widget() if entry is not None else None
            if widget is not None and widget not in (self.marker, self.off_toggle):
                widget.hide()
                widget.deleteLater()
        self.row_widgets: dict[str, ShortcutRow] = {}
        numbers = ranks(items)
        for item in items:                              # 启用的在上
            if item.enabled:
                self._add_row(numbers[item.id], item)
        off = [s for s in items if not s.enabled]
        opened = self.show_off
        self.off_toggle.setVisible(bool(off))
        if off:
            self.off_toggle.setText(("▾  " if opened else "▸  ") + tr("已停用 {n} 条", n=len(off)))
            self.rows.addWidget(self.off_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        if opened:
            for item in off:
                self._add_row(None, item)
        current = self.current()
        self.inspector.setVisible(current is not None)
        self.heading.setVisible(current is not None)
        if current is not None:
            number = numbers.get(current.id)
            mark = "○" if number is None else str(number)
            self.heading.setText(
                f'<span style="color:{color_of(number).name()}">{mark}</span>&nbsp;&nbsp;'
                f'{html.escape(_label(shortcuts.ACTIONS, current.action))}')
            self._fill(current)
        text = conflict_text(items)
        self.warning.setText(text)
        self.warning.setVisible(bool(text))

    def _add_row(self, number: int | None, item: Shortcut) -> None:
        row = ShortcutRow(item.id, number, _label(shortcuts.ACTIONS, item.action),
                          place_name(item), item.id == self.selected)
        row.setToolTip(f"{row.toolTip()} · {gesture_name(item)}")
        row.clicked.connect(self.select)
        row.dragging.connect(self._drag_row)
        row.dropped.connect(self._drop_row)
        row.eye.clicked.connect(
            lambda _c=False, k=item.id, on=item.enabled: self.toggle(k, not on))
        row.drop_button.clicked.connect(lambda _c=False, k=item.id: self.remove(k))
        self.row_widgets[item.id] = row
        self.rows.addWidget(row)

    # ---------- 拖动改顺序 ----------
    def _others(self, key: str) -> list[ShortcutRow]:
        return [row for other, row in self.row_widgets.items() if other != key and row.on]

    def _slot(self, key: str, y: float) -> int:
        """指针在全局纵坐标 `y`：拖着的这条该插在其余启用条目的第几个。"""
        return sum(1 for row in self._others(key)
                   if row.mapToGlobal(row.rect().center()).y() < y)

    def _drag_row(self, key: str, y: float) -> None:
        others = self._others(key)
        if not others:
            return
        index = self._slot(key, y)
        edge = (others[index].y() - 3 if index < len(others)
                else others[-1].geometry().bottom() + 1)
        body = self.marker.parentWidget()
        assert body is not None
        self.marker.setGeometry(4, max(0, edge), body.width() - 8, 2)
        self.marker.show()
        self.marker.raise_()

    def _drop_row(self, key: str, y: float) -> None:
        self.marker.hide()
        self.move_to(key, self._slot(key, y))

    def move_to(self, key: str, index: int) -> None:
        """挪成启用条目里的第 `index` 个（从 0 数）：靠前的优先。停用的原地不动。"""
        items = self.items
        on = [s for s in items if s.enabled]
        moved = next((s for s in on if s.id == key), None)
        if moved is None:
            return
        rest = [s for s in on if s.id != key]
        rest.insert(max(0, min(index, len(rest))), moved)
        if rest != on:
            queue = iter(rest)
            self._store([next(queue) if s.enabled else s for s in items])
        self.selected = key
        self.reload()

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
        self.where.setVisible(item.zoned)          # 身前任意处的做法没有判定区
        hand_ok = (item.zoned or item.gesture == "flip") and item.gesture != "both"
        self.titles["hand"].setVisible(hand_ok)
        self.combos["hand"].setVisible(hand_ok)
        keyed = item.gesture not in shortcuts.NO_BUTTON
        self.titles["button"].setVisible(keyed)
        self.combos["button"].setVisible(keyed)
        self.titles["hold"].setVisible(item.gesture in shortcuts.TIMED)
        self.hold.setVisible(item.gesture in shortcuts.TIMED)
        self.titles["reach"].setVisible(item.gesture in shortcuts.DISTANCED)
        self.reach.setVisible(item.gesture in shortcuts.DISTANCED)
        self.titles["direction"].setVisible(item.gesture == "swipe")
        self.combos["direction"].setVisible(item.gesture == "swipe")

    # ---------- 开关 ----------
    def open(self) -> None:
        if self.hosted:
            self.setGeometry(self.owner.rect())
        else:
            screen = self.owner.screen() or QGuiApplication.primaryScreen()
            area = screen.availableGeometry()
            width = min(WINDOW_SIZE[0], area.width() - 40)
            height = min(WINDOW_SIZE[1], area.height() - 60)
            self.resize(width, height)
            center = self.owner.frameGeometry().center()
            self.move(max(area.left(), min(center.x() - width // 2, area.right() - width)),
                      max(area.top(), min(center.y() - height // 2, area.bottom() - height)))
        self.show()
        self.raise_()
        if not self.hosted:
            self.activateWindow()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.owner:
            if event.type() == QEvent.Type.Hide:
                self.hide()                     # 收进托盘：一起藏起来，草稿留着
            elif event.type() == QEvent.Type.Close:
                self.close()
            elif event.type() == QEvent.Type.Resize and self.hosted:
                self.setGeometry(self.owner.rect())
        return False

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    def showEvent(self, event) -> None:
        self._live.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._live.stop()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self.owner.removeEventFilter(self)
        self.closed.emit()
        super().closeEvent(event)

    # ---------- 实时手柄 ----------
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
