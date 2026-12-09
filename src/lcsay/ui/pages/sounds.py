"""音效板页：导入自己的音频（可一次选多个），每条设热键，播放到选定的设备。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ... import soundpad, tts_route
from ...hotkey import canonical, format_hotkey
from ...i18n import tr
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox
from ..hotkeys import is_modifier_event, key_from_qt, modifiers_from_qt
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


class SoundsPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self.rows: list[QWidget] = []
        self._build_top()
        self._build_list()
        self.body.addStretch(1)
        self.reload_devices()
        self.rebuild()

    # ---------- 上半：设备、音量、导入 ----------
    def _build_top(self) -> None:
        card = Card("音效板",
                    tr("导入你自己的音频，给每个设一个热键，按键就播放到下面选的设备。软件不自带任何音效。"),
                    parent=self)
        self.form = FormBuilder(self.ctx, card.grid, card)
        self.output = Combo(card)
        self.output.currentIndexChanged.connect(lambda _i: self._chosen(self.output,
                                                                        "soundpad_output"))
        self.form.add_row("播放到", self.output)
        self.monitor = Combo(card)
        self.monitor.currentIndexChanged.connect(lambda _i: self._chosen(self.monitor,
                                                                        "soundpad_monitor"))
        self.form.add_row("同时放给自己听", self.monitor)
        self.form.slider("soundpad_volume", "音量", 0.05, 1.0, 0.05,
                         lambda v: f"{round(v * 100)}%")
        self.stop_key = HotkeyButton(self.ctx.settings.soundpad_stop_hotkey, card)
        self.stop_key.on_change = self._set_stop_key
        self.form.add_row("停止所有音效的热键", hbox(self.stop_key, -1))
        self.import_btn = QPushButton(tr("导入音频…"), card)
        self.import_btn.setProperty("kind", "primary")
        self.import_btn.clicked.connect(self.import_dialog)
        self.stop_btn = QPushButton(tr("全部停止"), card)
        self.stop_btn.clicked.connect(lambda: self.ctx.bridge.post("sound_stop", {}))
        holder = QWidget(card)
        holder.setLayout(hbox(self.import_btn, self.stop_btn, -1))
        self.form.add_full(holder)
        copy = tr("支持 wav / mp3 / flac / ogg，可以一次选多个；文件会复制一份到软件的数据目录。")
        cable = tr("要让对方听到，「播放到」选虚拟声卡（VB-CABLE），并把它设成游戏里的麦克风。")
        hint = QLabel(f"{copy}\n{cable}", card)
        hint.setProperty("role", "hint")
        hint.setWordWrap(True)
        self.form.add_full(hint)
        self.body.addWidget(card)

    def reload_devices(self) -> None:
        s = self.ctx.settings
        names = [d["name"] for d in tts_route.wasapi_devices("output")]
        for combo, first, wanted in ((self.output, tr("自动（优先 VB-CABLE）"), s.soundpad_output),
                                     (self.monitor, tr("不监听"), s.soundpad_monitor)):
            shown = [*names, wanted] if wanted and wanted not in names else names
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(first, "")
            for name in shown:
                combo.addItem(name, name)
            combo.setCurrentIndex(max(0, combo.findData(wanted)))
            combo.blockSignals(False)

    def _chosen(self, combo: Combo, key: str) -> None:
        setattr(self.ctx.settings, key, str(combo.currentData() or ""))
        self.ctx.schedule_save()

    def _set_stop_key(self, spec: str) -> None:
        self.ctx.settings.soundpad_stop_hotkey = spec
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("soundpad_hotkeys")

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
        items = self.ctx.settings.soundpad_items
        if not items:
            empty = QLabel(tr("还没有音效。点上面的「导入音频…」，一次可以选很多个文件。"),
                           self.list_card)
            empty.setProperty("role", "hint")
            self.list_box.addWidget(empty)
            self.rows.append(empty)
            return
        for item in items:
            row = self._row(item)
            self.list_box.addWidget(row)
            self.rows.append(row)

    def _row(self, item: dict) -> QWidget:
        row = QFrame(self.list_card)
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(8)
        play = QPushButton("▶", row)
        play.setFixedWidth(40)
        play.setToolTip(tr("试听（放到上面选的设备）"))
        play.clicked.connect(lambda _c=False, i=item["id"]: self.ctx.bridge.post(
            "sound_play", {"id": i}))
        name = QLineEdit(item["name"], row)
        name.setMaxLength(soundpad.NAME_MAX)
        name.editingFinished.connect(lambda i=item["id"], w=name: self._rename(i, w.text()))
        key = HotkeyButton(item["hotkey"], row)
        key.on_change = lambda spec, i=item["id"]: self._set_hotkey(i, spec)
        delete = QPushButton(tr("删除"), row)
        delete.clicked.connect(lambda _c=False, i=item["id"]: self._delete(i))
        line.addWidget(play)
        line.addWidget(name, 1)
        line.addWidget(key)
        line.addWidget(delete)
        return row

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
