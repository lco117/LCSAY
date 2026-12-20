"""音效包页：导入自己的音频（可一次选多个），每条设热键，播放到选定的设备。"""

from __future__ import annotations

import webbrowser
from collections.abc import Callable
from functools import partial
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QKeyEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ... import soundpad, tts_route
from ...hotkey import canonical, format_hotkey
from ...i18n import tr
from .. import icons
from ..context import AppContext
from ..dialogs.tts_guide import show_sound_guide
from ..forms import Card, FormBuilder, hbox
from ..history.common import icon_button
from ..history.player import SeekBar, VolumeButton
from ..hotkeys import is_modifier_event, key_from_qt, modifiers_from_qt
from ..theme import current_tokens
from ..widgets.cable_button import ensure_cable
from ..widgets.controls import Combo
from . import Page, PageSpec

NO_CABLE = "__no_cable__"                # 下拉里「VB-CABLE」占位项的值（没装时）
SLIDE_MS = 150                          # 拖拽换位的滑动时长


class HotkeyButton(QPushButton):
    """一个按钮：点一下进入录制，按下组合键就记下来；Esc 取消，Delete / Backspace 清空。"""

    def __init__(self, spec: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.spec = spec
        self.recording = False
        self.setMinimumWidth(150)
        self._show()
        self.clicked.connect(self._start)
        self.on_change: Callable[[str], None] | None = None
        self.on_done: Callable[[], object] | None = None

    def _show(self) -> None:
        if self.recording:
            self.setText(tr("按组合键…"))
        else:
            self.setText(format_hotkey(self.spec) if self.spec else tr("未设置"))

    def _start(self) -> None:
        self.recording = True
        self._show()
        self.setFocus()

    def _finish(self, spec: str | None) -> None:
        self.recording = False
        if spec is not None and spec != self.spec:
            self.spec = spec
            if self.on_change is not None:
                self.on_change(spec)
        self._show()
        if self.on_done is not None:
            self.on_done()

    def focusOutEvent(self, event) -> None:
        if self.recording:
            self._finish(None)
        super().focusOutEvent(event)

    def event(self, event) -> bool:
        if self.recording and event.type() == event.Type.ShortcutOverride:
            event.accept()                       # Esc 等按键归录制，别被窗口快捷键截走
            return True
        return super().event(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self.recording:
            super().keyPressEvent(event)
            return
        mods = modifiers_from_qt(event.modifiers())
        if is_modifier_event(event):
            self.setText(mods or tr("按组合键…"))
            return
        if event.key() == Qt.Key.Key_Escape and not mods:
            self._finish(None)
            return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and not mods:
            self._finish("")
            return
        key = key_from_qt(event)
        if key is None:
            return
        self._finish(canonical(f"{mods}+{key}" if mods else key))


class DragHandle(QLabel):
    """行首的拖拽手柄：按住上下拖就换顺序。三个回调拿到的都是屏幕 y 坐标。"""

    def __init__(self, on_press: Callable[[int], None], on_move: Callable[[int], None],
                 on_drop: Callable[[], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_press, self._on_move, self._on_drop = on_press, on_move, on_drop
        self.setPixmap(icons.icon("grip", current_tokens().dim, 16, 2.8).pixmap(16, 16))
        self.setFixedSize(20, 28)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip(tr("拖动排序"))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._on_press(round(event.globalPosition().y()))

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._on_move(round(event.globalPosition().y()))

    def mouseReleaseEvent(self, event) -> None:
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._on_drop()


class NameField(QStackedWidget):
    """名字：平时是一行字，放不下以「…」结尾；点一下才变成输入框。"""

    def __init__(self, name: str, on_rename: Callable[[str], None],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.name = name
        self._on_rename = on_rename
        self.setFixedSize(200, 30)
        self.label = QLabel(self)
        self.label.setCursor(Qt.CursorShape.IBeamCursor)
        self.label.installEventFilter(self)
        self.edit = QLineEdit(self)
        self.edit.setMaxLength(soundpad.NAME_MAX)
        self.edit.editingFinished.connect(self.commit)
        self.edit.installEventFilter(self)
        self.addWidget(self.label)
        self.addWidget(self.edit)
        self._show_name()

    def _show_name(self) -> None:
        self.label.setText(self.label.fontMetrics().elidedText(
            self.name, Qt.TextElideMode.ElideRight, self.width() - 8))
        self.label.setToolTip(f"{self.name}\n{tr('点击改名')}")

    def start(self) -> None:
        self.edit.setText(self.name)
        self.setCurrentWidget(self.edit)
        self.edit.setFocus()
        self.edit.selectAll()

    def commit(self) -> None:
        if self.currentWidget() is not self.edit:
            return
        text = self.edit.text().strip()
        self.setCurrentWidget(self.label)
        if text and text != self.name:
            self.name = text
            self._on_rename(text)
        self._show_name()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange) and hasattr(
                self, "edit"):
            self._show_name()                    # 样式表换了字体，省略号的位置要重算

    def eventFilter(self, obj, event) -> bool:
        if obj is self.label and event.type() == QEvent.Type.MouseButtonRelease:
            self.start()
            return True
        if (obj is self.edit and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape):
            self.setCurrentWidget(self.label)    # Esc：不改
            return True
        return super().eventFilter(obj, event)


class HotkeyPopup(QFrame):
    """「设置热键」弹出的小框：一打开就在录，录完自己关。"""

    def __init__(self, spec: str, on_change: Callable[[str], None],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup)
        self.setProperty("role", "popover")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        hint = QLabel(tr("按组合键。Esc 取消，Delete 清空。"), self)
        hint.setProperty("role", "hint")
        self.button = HotkeyButton(spec, self)
        self.button.on_change = on_change
        self.button.on_done = self.close
        lay.addWidget(hint)
        lay.addWidget(self.button)


#: 推荐的音效站（只给链接，软件不托管、不推荐具体某条音效）
SOUND_SITES = (
    ("Myinstants", "https://www.myinstants.com"),
    ("101soundboards", "https://www.101soundboards.com"),
    ("Uwupad", "https://uwupad.me"),
    ("Freesound", "https://freesound.org"),
)


def audio_paths(urls: list[str]) -> list[str]:
    """拖进来的路径：文件原样收，文件夹取其中（一层）的音频文件。"""
    out: list[str] = []
    for raw in urls:
        path = Path(raw)
        if path.is_dir():
            out.extend(str(f) for f in sorted(path.iterdir())
                       if f.suffix.lower() in soundpad.EXTENSIONS)
        else:
            out.append(raw)
    return out


class DropZone(QFrame):
    """虚线框：把音频文件拖进来就导入，点一下是浏览选文件。"""

    def __init__(self, on_files: Callable[[list[str]], None], on_browse: Callable[[], None],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_files = on_files
        self._on_browse = on_browse
        self._over = False
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 22, 20, 22)
        lay.setSpacing(4)
        self.title = QLabel(tr("拖音频文件到这里，或点击选择"), self)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub = QLabel(tr("wav · mp3 · flac · ogg，可多选或拖文件夹"), self)
        sub.setProperty("role", "hint")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setWordWrap(True)
        for label in (self.title, sub):
            label.setStyleSheet("background: transparent;")
            lay.addWidget(label)

    def paintEvent(self, event) -> None:
        """虚线框自己画：样式表画圆角虚线时四个角是实线、直边时有时无。"""
        over = self._over
        accent = QColor(current_tokens().accent)
        fill, line = QColor(accent), QColor(accent)
        fill.setAlpha(40 if over else 22 if self.underMouse() else 12)
        line.setAlpha(255 if over else 210 if self.underMouse() else 165)
        pen = QPen(line, 2.0 if over else 1.5)
        pen.setDashPattern([5, 4])
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(pen)
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 12, 12)

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)

    def _local_files(self, event) -> list[str]:
        return [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]

    def _set_over(self, over: bool) -> None:
        """拖着文件悬在框上时换成亮一些的样子。"""
        self._over = over
        self.update()
        self.title.setText(tr("松开即导入") if over else tr("拖音频文件到这里，或点击选择"))

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls() and self._local_files(event):
            event.acceptProposedAction()
            self._set_over(True)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._set_over(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self._set_over(False)
        files = audio_paths(self._local_files(event))
        if files:
            event.acceptProposedAction()
            self._on_files(files)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self._on_browse()
        super().mouseReleaseEvent(event)


class SoundsPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self.rows: list[QWidget] = []
        # 每行的：播放按钮、进度条、时间、音量按钮
        self.live: dict[str, tuple[QToolButton, SeekBar, QLabel, VolumeButton]] = {}
        self._shown_state: dict[str, tuple[str, int, float]] = {}
        self._order: list[str] = []
        self._dragging: str | None = None
        self._slots: list[QPoint] = []           # 拖动开始时各个位置的左上角
        self._grab = 0                           # 鼠标按在被拖那一行里的高度
        self._timer = QTimer(self)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._tick)
        self._build_top()
        self._build_list()
        self._build_sites()
        self.body.addStretch(1)
        self.reload_devices()
        self.rebuild()

    # ---------- 上半：设备、音量、导入 ----------
    def _build_top(self) -> None:
        card = Card("音效包", "按热键播放你导入的音频。", parent=self)
        self.form = FormBuilder(self.ctx, card.grid, card)
        self.output = Combo(card)
        self.output.currentIndexChanged.connect(lambda _i: self._chosen(self.output,
                                                                        "soundpad_output"))
        self.form.add_row("播放到", self.output)
        self.form.hint("对方要听到：选 VB-CABLE。")
        self.monitor = self.form.check("soundpad_monitor", "同时放给自己听")
        self.form.hint("用「发送与悬浮条」页选的播放设备。")
        self.stop_btn = QPushButton(tr("全部停止"), card)
        self.stop_btn.clicked.connect(lambda: self.ctx.bridge.post("sound_stop", {}))
        holder = QWidget(card)
        self.guide_btn = QPushButton(tr("开启步骤"), card)
        self.guide_btn.clicked.connect(lambda _c=False: self._open_guide())
        holder.setLayout(hbox(self.guide_btn, self.stop_btn, -1))
        self.form.add_full(holder)
        self.body.addWidget(card)
        add = Card("添加音效", "文件会复制一份保存，原文件可以删。", parent=self)
        self.drop = DropZone(self.import_paths, self.import_dialog, add)
        add.grid.addWidget(self.drop, 0, 0, 1, 2)
        self.body.addWidget(add)

    def _open_guide(self) -> None:
        if self.ctx.host is not None:
            show_sound_guide(self.ctx.host, self.ctx.flash)

    # ---------- 找音效 ----------
    def _build_sites(self) -> None:
        card = Card("找音效", "软件不带音效，可以去这些网站找。", parent=self)
        buttons = []
        for name, url in SOUND_SITES:
            btn = QPushButton(name, card)
            btn.setToolTip(url)
            btn.clicked.connect(lambda _c=False, u=url: webbrowser.open(u))
            buttons.append(btn)
        holder = QWidget(card)
        holder.setLayout(hbox(*buttons, -1))
        card.grid.addWidget(holder, 0, 0, 1, 2)
        note = QLabel(tr("版权归原作者，使用前请确认许可。"), card)
        note.setProperty("role", "hint")
        note.setWordWrap(True)
        card.grid.addWidget(note, 1, 0, 1, 2)
        self.body.addWidget(card)

    def reload_devices(self) -> None:
        s = self.ctx.settings
        names = [d["name"] for d in tts_route.wasapi_devices("output")]
        wanted = s.soundpad_output
        shown = [*names, wanted] if wanted and wanted not in names else names
        combo = self.output
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr("自动（优先 VB-CABLE）"), "")
        for name in shown:
            combo.addItem(name, name)
        if not any(n.startswith(tts_route.CABLE_OUT) for n in shown):
            combo.addItem(tr("VB-CABLE"), NO_CABLE)         # 没装：留个位置，选它时提示去安装
        combo.setCurrentIndex(max(0, combo.findData(wanted)))
        combo.blockSignals(False)

    def _chosen(self, combo: Combo, key: str) -> None:
        if combo.currentData() == NO_CABLE:
            ensure_cable(self.ctx)
            self.reload_devices()                           # 退回原来选的
            return
        setattr(self.ctx.settings, key, str(combo.currentData() or ""))
        self.ctx.schedule_save()

    # ---------- 下半：列表 ----------
    def _build_list(self) -> None:
        self.list_card = Card("音效列表", parent=self)
        self.list_box = QVBoxLayout()
        self.list_box.setSpacing(6)
        holder = QWidget(self.list_card)
        holder.setLayout(self.list_box)
        # 管全部音效的两项放在列表上头，和行里「只管这一条」的喇叭分开
        self.list_form = FormBuilder(self.ctx, self.list_card.grid, self.list_card)
        master = self.list_form.slider("soundpad_volume", "总音量", 0.05, 1.0, 0.05,
                                       lambda v: f"{round(v * 100)}%")
        master.hover_wheel = True
        master.valueChanged.connect(lambda _v: self._apply_volume())    # 设置先写好了
        self.list_form.check("soundpad_normalize", "响度对齐")
        self.list_form.add_full(holder)
        self.body.addWidget(self.list_card)

    def rebuild(self) -> None:
        for row in self.rows:
            row.setParent(None)
            row.deleteLater()
        self.rows.clear()
        self._dragging = None
        for *_rest, volume in self.live.values():
            if volume.popup is not None:                  # 弹出的滑条挂在窗口上，一起收掉
                volume.popup.deleteLater()
        self.live.clear()
        self._shown_state.clear()
        items = self.ctx.settings.soundpad_items
        if not items:
            empty = QLabel(tr("还没有音效。"),
                           self.list_card)
            empty.setProperty("role", "hint")
            self.list_box.addWidget(empty)
            self.rows.append(empty)
            return
        self._order = [i["id"] for i in items]
        for item in items:
            row = self._row(item)
            self.list_box.addWidget(row)
            self.rows.append(row)

    def _row(self, item: dict) -> QWidget:
        """一条音效：样子和会话历史底部的回放条一样。"""
        ident = item["id"]
        row = QFrame(self.list_card)
        row.setProperty("role", "player")
        line = QHBoxLayout(row)
        line.setContentsMargins(12, 6, 12, 6)
        line.setSpacing(10)
        grip = DragHandle(partial(self._drag_start, ident), self._drag,
                          self._drop_done, row)
        play = icon_button("play", tr("播放"), row)
        play.clicked.connect(lambda _c=False, i=ident: self.ctx.bridge.post(
            "sound_toggle", {"id": i}))
        if soundpad.missing(item):
            play.setEnabled(False)
            play.setToolTip(tr("文件丢失，请删除后重新导入"))
        name = NameField(item["name"], partial(self._rename, ident), row)
        bar = SeekBar(row)
        bar.seek_requested.connect(lambda frac, i=ident: self._seek(i, frac))
        total = item.get("seconds", 0.0)
        bar.duration = total
        time = QLabel(f"0.00 / {total:.2f} s" if total else "", row)
        time.setProperty("role", "dim")
        volume = VolumeButton(item.get("volume", 1.0), row)
        volume.changed.connect(lambda v, i=ident: self._set_volume(i, v))
        more = icon_button("more", tr("更多"), row)
        more.clicked.connect(lambda _c=False, i=ident, b=more: self._open_menu(i, b))
        for widget in (grip, play, name):
            line.addWidget(widget)
        line.addWidget(bar, 1)
        for tail in (time, volume, more):
            line.addWidget(tail)
        self.live[ident] = (play, bar, time, volume)
        return row

    # ---------- 「…」菜单：热键、删除 ----------
    def _menu(self, ident: str, anchor: QWidget) -> QMenu | None:
        item = soundpad.find(self.ctx.settings.soundpad_items, ident)
        if item is None:
            return None
        menu = QMenu(self)
        label = (tr("热键：{key}", key=format_hotkey(item["hotkey"])) if item["hotkey"]
                 else tr("设置热键"))
        menu.addAction(label, partial(self._record_hotkey, ident, anchor))
        menu.addAction(tr("删除"), partial(self._delete, ident))
        return menu

    def _open_menu(self, ident: str, anchor: QWidget) -> None:
        menu = self._menu(ident, anchor)
        if menu is not None:
            menu.aboutToHide.connect(menu.deleteLater)     # 不用 exec()：VR 里会停住画面
            menu.popup(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _record_hotkey(self, ident: str, anchor: QWidget) -> None:
        item = soundpad.find(self.ctx.settings.soundpad_items, ident)
        if item is None:
            return
        pop = HotkeyPopup(item["hotkey"], lambda spec: self._set_hotkey(ident, spec), self)
        pop.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        pop.adjustSize()
        corner = anchor.mapToGlobal(anchor.rect().bottomRight())
        pop.move(corner.x() - pop.width(), corner.y())
        pop.show()
        pop.button._start()

    def _apply_volume(self) -> None:
        pad = self.ctx.soundpad() if self.ctx.soundpad is not None else None
        if pad is not None:
            pad.apply_volume()

    def _set_volume(self, ident: str, value: float) -> None:
        items = self.ctx.settings.soundpad_items
        item = soundpad.find(items, ident)
        if item is None:
            return
        item["volume"] = soundpad.clamp_volume(value)
        pad = self.ctx.soundpad() if self.ctx.soundpad is not None else None
        if pad is not None:
            pad.set_volume(ident, item["volume"])
        self._store(items)

    # ---------- 拖拽排序 ----------
    # 拖的时候不动布局：被拖的行跟着鼠标走，别的行滑到空出来的位置，松手落位后才改布局。
    def _drag_start(self, ident: str, global_y: int) -> None:
        self._settle()
        self._dragging = ident
        self._slots = [row.pos() for row in self.rows]
        row = self.rows[self._order.index(ident)]
        self._grab = row.mapFromGlobal(QPoint(0, global_y)).y()
        row.raise_()

    def _drag(self, global_y: int) -> None:
        if self._dragging is None:
            return
        old = self._order.index(self._dragging)
        row = self.rows[old]
        holder = row.parentWidget()
        assert holder is not None
        top = holder.mapFromGlobal(QPoint(0, global_y)).y() - self._grab
        top = max(self._slots[0].y(), min(self._slots[-1].y(), top))
        row.move(row.x(), top)
        new = min(range(len(self._slots)), key=lambda n: abs(self._slots[n].y() - top))
        if new == old:
            return
        self.rows.insert(new, self.rows.pop(old))
        self._order.insert(new, self._order.pop(old))
        for n, other in enumerate(self.rows):
            if other is not row:
                self._slide(other, self._slots[n])

    def _slide(self, row: QWidget, to: QPoint) -> None:
        anim = row.findChild(QPropertyAnimation, "slide")
        if anim is None:
            anim = QPropertyAnimation(row, b"pos", row)
            anim.setObjectName("slide")
            anim.setDuration(SLIDE_MS)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.stop()
        anim.setStartValue(row.pos())
        anim.setEndValue(to)
        anim.start()

    def _drop_done(self) -> None:
        if self._dragging is None:
            return
        index = self._order.index(self._dragging)
        self._slide(self.rows[index], self._slots[index])
        self._dragging = None
        QTimer.singleShot(SLIDE_MS + 20, self, self._settle)
        items = self.ctx.settings.soundpad_items
        by_id = {i["id"]: i for i in items}
        ordered = [by_id[i] for i in self._order if i in by_id]
        if len(ordered) == len(items) and ordered != items:
            self._store(ordered)

    def _settle(self) -> None:
        """滑完了：把布局里的顺序改成界面上看到的顺序。"""
        if self._dragging is not None:
            return
        for n, row in enumerate(self.rows):
            if self.list_box.indexOf(row) != n:
                self.list_box.removeWidget(row)
                self.list_box.insertWidget(n, row)

    def _seek(self, ident: str, fraction: float) -> None:
        """点或拖进度条：正在放的跳到那里，没在放的从那里开始放。"""
        # 第一次放之前播放器还没建：交给应用去建，别在这儿拿空对象
        self.ctx.bridge.post("sound_seek", {"id": ident, "fraction": fraction})

    # ---------- 播放进度（图标换成暂停、进度条、时间） ----------
    def _tick(self) -> None:
        if self._dragging is not None:
            return                      # 拖动中别改文字，免得布局把行弹回原位
        pad = self.ctx.soundpad() if self.ctx.soundpad is not None else None
        items = {i["id"]: i for i in self.ctx.settings.soundpad_items}
        for ident, (play, bar, time, _volume) in self.live.items():
            state, frac = pad.state(ident) if pad is not None else ("idle", 0.0)
            total = items.get(ident, {}).get("seconds", 0.0)
            if not total and pad is not None:
                total = pad.duration(ident)               # 早先导入的没记时长，放过一次就有了
            shown = (state, round(frac * 1000), total)
            if self._shown_state.get(ident) == shown:
                continue
            self._shown_state[ident] = shown
            name = "pause" if state == "playing" else "play"
            tip = tr("暂停") if state == "playing" else tr("播放")
            play.setIcon(icons.icon(name, current_tokens().dim, 16))
            if play.isEnabled():
                play.setToolTip(tip)
                play.setAccessibleName(tip)
            bar.duration = total
            bar.setValue(shown[1])
            time.setText(f"{frac * total:.2f} / {total:.2f} s" if total else "")

    def showEvent(self, event) -> None:
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _store(self, items: list[dict], hotkeys: bool = False) -> None:
        self.ctx.settings.soundpad_items = items
        self.ctx.schedule_save()
        if hotkeys:
            self.ctx.settings_changed.emit("soundpad_hotkeys")

    def _rename(self, ident: str, text: str) -> None:
        items = self.ctx.settings.soundpad_items
        item = soundpad.find(items, ident)
        text = text.strip()
        if item is not None and text and text != item["name"]:
            item["name"] = text[:soundpad.NAME_MAX]
            self._store(items)

    def _set_hotkey(self, ident: str, spec: str) -> None:
        items = self.ctx.settings.soundpad_items
        item = soundpad.find(items, ident)
        if item is not None:
            item["hotkey"] = spec
            self._store(items, hotkeys=True)
            self.rebuild_later()

    def rebuild_later(self) -> None:
        """热键注册结果出来后在按钮旁标一下哪个没生效。"""
        notes = self.ctx.hotkeys.notes if self.ctx.hotkeys is not None else {}
        for row, item in zip(self.rows, self.ctx.settings.soundpad_items, strict=False):
            note = notes.get(f"sound:{item['id']}")
            if note is not None and note[1] is False:
                row.setToolTip(note[0])
                self.ctx.flash(f"{item['name']}：{note[0]}")

    def _delete(self, ident: str) -> None:
        items = self.ctx.settings.soundpad_items
        item = soundpad.find(items, ident)
        if item is None:
            return
        soundpad.remove_file(item)
        self._store([i for i in items if i["id"] != ident], hotkeys=True)
        self.rebuild()

    # ---------- 导入 ----------
    def import_dialog(self) -> None:
        patterns = " ".join(f"*{ext}" for ext in soundpad.EXTENSIONS)
        files, _ = QFileDialog.getOpenFileNames(
            self, tr("选择音频（可多选）"), "", f"{tr('音频')} ({patterns})")
        if files:
            self.import_paths(files)

    def import_paths(self, files: list[str]) -> None:
        items = self.ctx.settings.soundpad_items
        added, failed = soundpad.import_files(files, items)
        if added:
            self._store([*items, *added])
            self.rebuild()
        if failed:
            shown = "、".join(failed[:3]) + (" …" if len(failed) > 3 else "")
            self.ctx.flash(tr("有 {n} 个文件没收进来（格式不支持或打不开）：{names}",
                              n=len(failed), names=shown))
        elif added:
            self.ctx.flash(tr("已导入 {n} 个音效", n=len(added)))

    def on_shown(self) -> None:
        self.reload_devices()
