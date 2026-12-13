"""VR 快捷键的编辑窗口：左边是戴头显的三维小人，右边是清单和选中那一条的设置。

一条快捷键分三段说清楚：做什么（功能）、怎么按（按键与做法）、在哪里（判定区）。
平时是单独的窗口；主窗口正搬在 VR 里时做成盖住主窗口的子控件，头显里也看得到。
改过之后整套存进 `settings.vr_shortcuts`；没动过时按旧开关算（`shortcuts.defaults`）。
"""

from __future__ import annotations

import uuid
from dataclasses import replace

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QKeyEvent, QStandardItemModel
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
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
from ..history.common import icon_button
from .controls import Combo, DoubleSpinBox
from .zone_view import MOVE, ROTATE, SCALE, ZoneView

LIVE_MS = 100
HAND_NAMES = ("left", "right")
SIDE_WIDTH = 400                        # 右边一栏
LIST_MAX = 200                          # 清单最多占这么高，再多就滚
WINDOW_SIZE = (1120, 860)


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


def conflict_text(items: list[Shortcut]) -> str:
    """同一个位置、同一个做法的两条：说清楚是哪两条。"""
    found = {s.id: s for s in items}
    return "\n".join(
        tr("「{a}」和「{b}」在同一个位置、同一个做法，只会触发其中一个。",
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
    #: 快捷键改过了（VR 页的摘要跟着刷新）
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
        self.setObjectName("shortcutEditor")
        self.setWindowTitle(tr("编辑 VR 快捷键"))
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        columns = QHBoxLayout(self)
        columns.setContentsMargins(14, 14, 14, 14)
        columns.setSpacing(14)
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
        column.setSpacing(8)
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
        column.addLayout(hbox(bar, -1))
        column.addLayout(hbox(*views, -1))

        self.view = ZoneView(self)
        self.view.labels = lambda s: _label(shortcuts.ACTIONS, s.action)
        self.view.picked.connect(self.select)
        self.view.edited.connect(self._dragged)
        self.view.committed.connect(self._commit)
        self.view.setMinimumHeight(320)
        self.view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        column.addWidget(self.view, 1)
        hint = QLabel(tr("拖箭头移动、拖圆环旋转、拖方块缩放（按住 Ctrl 对齐网格）；空白处拖动转视角，点一下视图后能用滚轮缩放，W / E / R 切换工具。"), self)  # noqa: E501
        hint.setProperty("role", "hint")
        hint.setWordWrap(True)
        column.addWidget(hint)
        return column

    # ---------- 右边：清单与设置 ----------
    def _side(self) -> QWidget:
        side = QWidget(self)
        side.setFixedWidth(SIDE_WIDTH)
        column = QVBoxLayout(side)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        head = QLabel(tr("快捷键清单"), side)
        head.setProperty("role", "h2")
        column.addWidget(head)
        body = QWidget()
        self.rows = QVBoxLayout(body)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(4)
        self.rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.list_area = _scroll(body, side)
        column.addWidget(self.list_area)
        add = QPushButton(tr("添加快捷键"), side)
        add.clicked.connect(lambda _c=False: self.add())
        reset = QPushButton(tr("恢复默认"), side)
        reset.setProperty("kind", "ghost")
        reset.clicked.connect(lambda _c=False: self.reset())
        column.addLayout(hbox(add, reset, -1))
        self.warning = QLabel(side)
        self.warning.setProperty("role", "warning")
        self.warning.setWordWrap(True)
        column.addWidget(self.warning)
        column.addWidget(_scroll(self._inspector(), side), 1)
        note = QLabel(tr("游戏同样会收到这些按键。自己改过 SteamVR 按键绑定的话，要在那里给新增的握把、A / B 等动作绑上键。"), side)  # noqa: E501
        note.setProperty("role", "hint")
        note.setWordWrap(True)
        done = QPushButton(tr("完成"), side)
        done.setProperty("kind", "primary")
        done.clicked.connect(lambda _c=False: self.close())
        foot = QHBoxLayout()
        foot.addWidget(note, 1)
        foot.addWidget(done, 0, Qt.AlignmentFlag.AlignBottom)
        column.addLayout(foot)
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
        self.mirror = QCheckBox(tr("左右对称（两边都能触发）"), self.where)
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
        return shortcuts.resolve(self.ctx.settings)

    def current(self) -> Shortcut | None:
        return next((s for s in self.items if s.id == self.selected), None)

    def _store(self, items: list[Shortcut]) -> None:
        self.ctx.settings.vr_shortcuts = [s.to_dict() for s in items]
        self.ctx.schedule_save()
        self.changed.emit()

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
        self.changed.emit()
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
        total = 0
        for item in items:
            row = self._row(item)
            self.rows.addWidget(row)
            total += row.sizeHint().height() + self.rows.spacing()
        # 刚加进去还没显示的行，布局算总高时不计，只能自己加
        self.list_area.setFixedHeight(min(LIST_MAX, total) if items else 0)
        current = self.current()
        self.inspector.setVisible(current is not None)
        if current is not None:
            self._fill(current)
        text = conflict_text(items)
        self.warning.setText(text)
        self.warning.setVisible(bool(text))

    def _row(self, item: Shortcut) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 4, 0)
        check = QCheckBox(row)
        check.setChecked(item.enabled)
        check.setToolTip(tr("启用"))
        check.setAccessibleName(tr("启用"))
        check.clicked.connect(lambda on, k=item.id: self.toggle(k, bool(on)))
        action = _label(shortcuts.ACTIONS, item.action)
        detail = f"{gesture_name(item)} · {place_name(item)}"
        button = QPushButton(f"{action}\n{detail}", row)
        button.setProperty("kind", "item")
        button.setCheckable(True)
        button.setChecked(item.id == self.selected)
        button.setMinimumWidth(0)
        button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        button.setToolTip(f"{action}\n{detail}")
        button.clicked.connect(lambda _c=False, k=item.id: self.select(k))
        drop = icon_button("trash", tr("删除"), row)
        drop.clicked.connect(lambda _c=False, k=item.id: self.remove(k))
        layout.addWidget(check)
        layout.addWidget(button, 1)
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
        self.where.setVisible(item.zoned)          # 身前任意处的做法没有判定区
        self.titles["hand"].setVisible(item.zoned and item.gesture != "both")
        self.combos["hand"].setVisible(item.zoned and item.gesture != "both")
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
            if event.type() in (QEvent.Type.Hide, QEvent.Type.Close):
                self.close()                    # 主窗口收进托盘时一起收掉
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
