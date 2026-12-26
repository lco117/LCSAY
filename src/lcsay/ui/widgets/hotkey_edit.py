"""录制热键：点「录制」，下一次按键就是新的组合。

`HotkeyRecorder` 只管录，「通用与关于」页一个录制器管所有行；`HotkeyField` 是放在别的设置页里的
一行，录完马上生效。两处改的是同一项设置。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QWidget

from ...hotkey import HotkeyError, bare_key_allowed, canonical, format_hotkey, parse_hotkey
from ...i18n import tr
from ...ui_common import HOTKEY_DEFAULTS
from ..context import AppContext
from ..forms import hbox
from ..hotkeys import is_modifier_event, key_from_mouse, key_from_qt, modifiers_from_qt


def set_note(label: QLabel, text: str, ok: bool | None) -> None:
    """热键后面那句注册结果：成了是绿的，没成是红的，其余是灰的。"""
    label.setText(text)
    role = "hint" if ok is None else ("ok" if ok else "danger")
    if label.property("role") != role:
        label.setProperty("role", role)
        label.style().unpolish(label)
        label.style().polish(label)


class HotkeyRecorder(QObject):
    #: 录好了：(哪一行, 组合)
    recorded = Signal(str, str)

    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.recording: str | None = None
        self.entries: dict[str, QLineEdit] = {}
        self.buttons: dict[str, QPushButton] = {}

    def add(self, key: str, parent: QWidget) -> tuple[QLineEdit, QPushButton]:
        """一行的输入框和「录制」按钮。"""
        entry = QLineEdit(str(getattr(self.ctx.settings, key, "") or ""), parent)
        entry.setFixedWidth(200)
        entry.installEventFilter(self)
        button = QPushButton(tr("录制"), parent)
        button.setProperty("desktopOnly", True)     # 要实体键盘
        button.clicked.connect(lambda _c=False: self.toggle(key))
        self.entries[key], self.buttons[key] = entry, button
        return entry, button

    def toggle(self, key: str) -> None:
        """再点同一个按钮是取消。"""
        if self.recording is not None:
            same = self.recording == key
            self.stop(cancel=True)
            if same:
                return
        self.recording = key
        self.buttons[key].setText(tr("按组合键…"))
        self.entries[key].setFocus()
        application = QApplication.instance()
        if application is not None:
            application.installEventFilter(self)    # 鼠标侧键按在哪儿都要录到
        self.ctx.flash(tr("按下想用的组合键或鼠标侧键；单按 Esc 取消"))

    def stop(self, cancel: bool = False) -> None:
        self.recording = None
        application = QApplication.instance()
        if application is not None:
            application.removeEventFilter(self)
        for button in self.buttons.values():
            button.setText(tr("录制"))
        if cancel:
            self.ctx.flash(tr("已取消录制"))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if self.recording is None:
            return False
        if event.type() == QEvent.Type.MouseButtonPress:
            assert isinstance(event, QMouseEvent)
            side = key_from_mouse(event.button())
            if side is None:
                return False
            self._take(modifiers_from_qt(event.modifiers()), side)
            return True
        if watched is not self.entries.get(self.recording):
            return False
        if event.type() == QEvent.Type.ShortcutOverride:
            event.accept()                          # 录制中：Esc 等按键归录制，别被窗口快捷键截走
            return True
        if event.type() != QEvent.Type.KeyPress:
            return False
        assert isinstance(event, QKeyEvent)
        mods = modifiers_from_qt(event.modifiers())
        if is_modifier_event(event):
            self.buttons[self.recording].setText(mods or tr("按组合键…"))
            return True
        if event.key() == Qt.Key.Key_Escape and not mods:
            self.stop(cancel=True)
            return True
        if (event.modifiers() & Qt.KeyboardModifier.KeypadModifier
                and event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            # Windows 在 Shift+小键盘时会先替你松开 Shift，录得到、按不出
            self.ctx.flash(tr("Shift + 小键盘的组合按不出来，换一个键"))
            return True
        key = key_from_qt(event)
        if key is not None:
            self._take(mods, key)
        return True

    def _take(self, mods: str, key: str) -> None:
        row = self.recording
        if row is None:
            return
        if not mods and not bare_key_allowed(key):
            self.ctx.flash(tr("热键至少要带一个修饰键（Ctrl / Alt / Shift / Win）"))
            return
        self.stop()
        self.recorded.emit(row, canonical(f"{mods}+{key}" if mods else key))


class HotkeyField(QWidget):
    """放在功能自己那一页的一行热键：录完、或者手打完离开输入框，马上生效。"""

    def __init__(self, ctx: AppContext, key: str, parent: QWidget) -> None:
        super().__init__(parent)
        assert ctx.hotkeys is not None
        self.ctx, self.key, self.hotkeys = ctx, key, ctx.hotkeys
        self.recorder = HotkeyRecorder(ctx, self)
        self.entry, self.record = self.recorder.add(key, self)
        self.status = QLabel("", self)
        self.status.setProperty("role", "hint")
        row = hbox(self.entry, self.record, 10, self.status, -1)
        row.setContentsMargins(0, 0, 0, 0)
        self.setLayout(row)
        self.recorder.recorded.connect(lambda _key, spec: self._change(spec))
        self.entry.editingFinished.connect(self._typed)
        self.hotkeys.changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        """热键在「通用与关于」页改过、注册结果变了，这里跟着变。"""
        if not self.entry.hasFocus():
            self.entry.setText(self.hotkeys.applied.get(self.key, ""))
        set_note(self.status, *self.hotkeys.notes.get(self.key, ("", None)))

    def _typed(self) -> None:
        if self.recorder.recording is None:
            self._change(self.entry.text().strip())

    def _change(self, raw: str) -> None:
        spec = canonical(raw) or canonical(HOTKEY_DEFAULTS[self.key])   # 清空 = 用默认的
        try:
            parse_hotkey(spec)
        except HotkeyError as exc:
            set_note(self.status, tr("格式不对"), False)
            self.ctx.flash(tr("热键 {hk} 认不出来：{why}").format(hk=raw, why=str(exc)[:60]))
            return
        self.entry.setText(spec)
        if spec != self.hotkeys.applied.get(self.key):
            self.hotkeys.change(self.key, spec)
            if self.hotkeys.notes.get(self.key, ("", None))[1]:
                self.ctx.flash(tr("热键已应用：{hk}", hk=format_hotkey(spec)))
