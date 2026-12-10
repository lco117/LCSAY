"""音效包页：导入自己的音频（可一次选多个），每条设热键，播放到选定的设备。"""

from __future__ import annotations

import webbrowser
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ... import soundpad, tts_route
from ...hotkey import canonical, format_hotkey
from ...i18n import tr
from .. import icons
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox
from ..history.common import icon_button
from ..history.player import VolumeButton
from ..hotkeys import is_modifier_event, key_from_qt, modifiers_from_qt
from ..theme import current_tokens
from ..widgets.controls import Combo
from . import Page, PageSpec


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
    """行首的拖拽手柄：按住上下拖就换顺序。"""

    def __init__(self, on_move: Callable[[int], None], on_drop: Callable[[], None],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_move, self._on_drop = on_move, on_drop
        self.setPixmap(icons.icon("grip", current_tokens().dim, 16, 2.8).pixmap(16, 16))
        self.setFixedSize(20, 28)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip(tr("拖动排序"))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._on_move(round(event.globalPosition().y()))

    def mouseReleaseEvent(self, event) -> None:
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._on_drop()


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
        self.setProperty("role", "dashed")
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
        lay.addWidget(self.title)
        lay.addWidget(sub)

    def _local_files(self, event) -> list[str]:
        return [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls() and self._local_files(event):
            event.acceptProposedAction()
            self.title.setText(tr("松开即导入"))
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self.title.setText(tr("拖音频文件到这里，或点击选择"))
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self.title.setText(tr("拖音频文件到这里，或点击选择"))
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
        self.live: dict[str, tuple[QToolButton, QProgressBar, QLabel, VolumeButton]] = {}
        self._shown_state: dict[str, tuple[str, int, float]] = {}
        self._order: list[str] = []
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
        self.form.slider("soundpad_volume", "音量", 0.05, 1.0, 0.05,
                         lambda v: f"{round(v * 100)}%")
        self.stop_btn = QPushButton(tr("全部停止"), card)
        self.stop_btn.clicked.connect(lambda: self.ctx.bridge.post("sound_stop", {}))
        holder = QWidget(card)
        holder.setLayout(hbox(self.stop_btn, -1))
        self.form.add_full(holder)
        self.body.addWidget(card)
        add = Card("添加音效", "文件会复制一份保存，原文件可以删。", parent=self)
        self.drop = DropZone(self.import_paths, self.import_dialog, add)
        add.grid.addWidget(self.drop, 0, 0, 1, 2)
        self.body.addWidget(add)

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
        combo.setCurrentIndex(max(0, combo.findData(wanted)))
        combo.blockSignals(False)

    def _chosen(self, combo: Combo, key: str) -> None:
        setattr(self.ctx.settings, key, str(combo.currentData() or ""))
        self.ctx.schedule_save()

    # ---------- 下半：列表 ----------
    def _build_list(self) -> None:
        self.list_card = Card("音效列表", parent=self)
        self.list_box = QVBoxLayout()
        self.list_box.setSpacing(6)
        holder = QWidget(self.list_card)
        holder.setLayout(self.list_box)
        self.list_card.grid.addWidget(holder, 0, 0, 1, 2)
        self.body.addWidget(self.list_card)

    def rebuild(self) -> None:
        for row in self.rows:
            row.setParent(None)
            row.deleteLater()
        self.rows.clear()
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
        grip = DragHandle(lambda y, i=ident: self._drag(i, y), self._drop_done, row)
        play = icon_button("play", tr("播放"), row)
        play.clicked.connect(lambda _c=False, i=ident: self.ctx.bridge.post(
            "sound_toggle", {"id": i}))
        if soundpad.missing(item):
            play.setEnabled(False)
            play.setToolTip(tr("文件丢失，请删除后重新导入"))
        name = QLineEdit(item["name"], row)
        name.setMaxLength(soundpad.NAME_MAX)
        name.setFixedWidth(170)
        name.editingFinished.connect(lambda i=ident, w=name: self._rename(i, w.text()))
        bar = QProgressBar(row)
        bar.setRange(0, 1000)
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        total = item.get("seconds", 0.0)
        time = QLabel(f"0.00 / {total:.2f} s" if total else "", row)
        time.setProperty("role", "dim")
        volume = VolumeButton(item.get("volume", 1.0), row)
        volume.changed.connect(lambda v, i=ident: self._set_volume(i, v))
        key = HotkeyButton(item["hotkey"], row)
        key.on_change = lambda spec, i=ident: self._set_hotkey(i, spec)
        delete = icon_button("close", tr("删除"), row)
        delete.clicked.connect(lambda _c=False, i=ident: self._delete(i))
        for widget in (grip, play, name):
            line.addWidget(widget)
        line.addWidget(bar, 1)
        for widget in (time, volume, key, delete):
            line.addWidget(widget)
        self.live[ident] = (play, bar, time, volume)
        return row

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
    def _drag(self, ident: str, global_y: int) -> None:
        """拖到哪一行的位置，就把这一行挪过去（只挪界面，松手才存）。"""
        old = self._order.index(ident)
        new = old
        for n, row in enumerate(self.rows):
            top = row.mapToGlobal(row.rect().topLeft()).y()
            if (n < old and global_y < top + row.height() / 2) or (
                    n > old and global_y > top + row.height() / 2):
                new = n
                if n < old:
                    break
        if new == old:
            return
        row = self.rows.pop(old)
        self.rows.insert(new, row)
        self._order.insert(new, self._order.pop(old))
        self.list_box.removeWidget(row)
        self.list_box.insertWidget(new, row)
        self.list_box.activate()

    def _drop_done(self) -> None:
        items = self.ctx.settings.soundpad_items
        by_id = {i["id"]: i for i in items}
        ordered = [by_id[i] for i in self._order if i in by_id]
        if len(ordered) == len(items) and ordered != items:
            self._store(ordered)

    # ---------- 播放进度（图标换成暂停、进度条、时间） ----------
    def _tick(self) -> None:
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
