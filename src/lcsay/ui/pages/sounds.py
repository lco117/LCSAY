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
    QSlider,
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


class VolumePopup(QFrame):
    """单条音效的音量：点喇叭按钮弹出，一根 10%～200% 的滑块；松手自动试听一下。"""

    def __init__(self, name: str, volume: float, on_change: Callable[[float], None],
                 on_release: Callable[[], None], parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup)
        self.setProperty("role", "card")
        self._on_change = on_change
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)
        head = QHBoxLayout()
        title = QLabel(name, self)
        title.setProperty("role", "h2")
        self.value = QLabel("", self)
        head.addWidget(title, 1)
        head.addWidget(self.value)
        lay.addLayout(head)
        self.slider = QSlider(Qt.Orientation.Horizontal, self)
        self.slider.setRange(round(soundpad.VOL_MIN * 100), round(soundpad.VOL_MAX * 100))
        self.slider.setValue(round(volume * 100))
        self.slider.setMinimumWidth(240)
        self.slider.valueChanged.connect(self._changed)
        self.slider.sliderReleased.connect(on_release)
        lay.addWidget(self.slider)
        ticks = QHBoxLayout()
        for text in ("10%", "100%", "200%"):
            label = QLabel(text, self)
            label.setProperty("role", "hint")
            ticks.addWidget(label)
            if text != "200%":
                ticks.addStretch(1)
        lay.addLayout(ticks)
        reset = QPushButton(tr("重置为 100%"), self)
        reset.clicked.connect(lambda: (self.slider.setValue(100), on_release()))
        lay.addWidget(reset)
        self._show_value()

    def _show_value(self) -> None:
        self.value.setText(f"{self.slider.value()}%")

    def _changed(self, pct: int) -> None:
        self._show_value()
        self._on_change(pct / 100)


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
        self.title = QLabel(tr("把音频文件拖到这里，或点击选择文件"), self)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub = QLabel(tr("wav / mp3 / flac / ogg，可一次拖入多个文件，也可以拖整个文件夹"), self)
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
            self.title.setText(tr("松开鼠标，导入这些文件"))
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self.title.setText(tr("把音频文件拖到这里，或点击选择文件"))
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self.title.setText(tr("把音频文件拖到这里，或点击选择文件"))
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
        self.live: dict[str, tuple[QPushButton, QProgressBar]] = {}    # 每行的 ▶ 按钮与进度条
        self._shown_state: dict[str, tuple[str, int]] = {}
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
        card = Card("音效包",
                    tr("导入你自己的音频，给每个设一个热键，按键就播放到下面选的设备。软件不自带任何音效。"),
                    parent=self)
        self.form = FormBuilder(self.ctx, card.grid, card)
        self.output = Combo(card)
        self.output.currentIndexChanged.connect(lambda _i: self._chosen(self.output,
                                                                        "soundpad_output"))
        self.form.add_row("播放到", self.output)
        self.monitor = self.form.check("soundpad_monitor", "同时放给自己听")
        self.form.hint("自己听用的设备，就是「发送与悬浮条」页里选的播放设备。")
        self.form.slider("soundpad_volume", "音量", 0.05, 1.0, 0.05,
                         lambda v: f"{round(v * 100)}%")
        self.drop = DropZone(self.import_paths, self.import_dialog, card)
        self.form.add_full(self.drop)
        self.stop_btn = QPushButton(tr("全部停止"), card)
        self.stop_btn.clicked.connect(lambda: self.ctx.bridge.post("sound_stop", {}))
        holder = QWidget(card)
        holder.setLayout(hbox(self.stop_btn, -1))
        self.form.add_full(holder)
        copy = tr("导入的文件会复制一份到软件的数据目录，原文件可以随便挪动或删除。")
        cable = tr("要让对方听到，「播放到」选虚拟声卡（VB-CABLE），并把它设成游戏里的麦克风。")
        stop = tr("「停止所有音效」的热键在「通用与关于」页的热键里设置。")
        hint = QLabel(f"{copy}\n{cable}\n{stop}", card)
        hint.setProperty("role", "hint")
        hint.setWordWrap(True)
        self.form.add_full(hint)
        self.body.addWidget(card)

    # ---------- 找音效 ----------
    def _build_sites(self) -> None:
        card = Card("找音效",
                    tr("软件不自带也不提供音效（比如各种 meme 音效）。可以到下面这些网站自己找，下载后拖进上面的虚线框。"),  # noqa: E501
                    parent=self)
        buttons = []
        for name, url in SOUND_SITES:
            btn = QPushButton(name, card)
            btn.setToolTip(url)
            btn.clicked.connect(lambda _c=False, u=url: webbrowser.open(u))
            buttons.append(btn)
        holder = QWidget(card)
        holder.setLayout(hbox(*buttons, -1))
        card.grid.addWidget(holder, 0, 0, 1, 2)
        note = QLabel(tr("版权提示：这类音效多半出自影视、游戏、视频，版权属于原作者；网站上的内容由网友上传，软件无法确认来源。请自行确认能不能用，直播、录视频或公开发布前尤其要留意。Freesound 上每个文件的许可证不同，下载前先看清。"), card)  # noqa: E501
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
        self.live.clear()
        self._shown_state.clear()
        items = self.ctx.settings.soundpad_items
        if not items:
            empty = QLabel(tr("还没有音效。把音频文件拖进上面的虚线框，或点一下它选择文件。"),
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
        play.setToolTip(tr("播放 / 暂停（放到上面选的设备）"))
        play.clicked.connect(lambda _c=False, i=item["id"]: self.ctx.bridge.post(
            "sound_toggle", {"id": i}))
        if soundpad.missing(item):
            play.setText("⚠")
            play.setEnabled(False)
            play.setToolTip(tr("这条音效的文件找不到了（可能被删了）。删掉这条，重新导入原文件。"))
        bar = QProgressBar(row)
        bar.setRange(0, 1000)
        bar.setTextVisible(False)
        bar.setFixedSize(110, 6)
        self.live[item["id"]] = (play, bar)
        name = QLineEdit(item["name"], row)
        name.setMaxLength(soundpad.NAME_MAX)
        name.editingFinished.connect(lambda i=item["id"], w=name: self._rename(i, w.text()))
        vol = QPushButton("", row)
        vol.setMinimumWidth(78)
        vol.setToolTip(tr("这条音效自己的音量（和上面的总音量相乘）"))
        self._paint_volume(vol, item.get("volume", 1.0))
        vol.clicked.connect(lambda _c=False, i=item["id"], b=vol: self._volume_popup(i, b))
        key = HotkeyButton(item["hotkey"], row)
        key.on_change = lambda spec, i=item["id"]: self._set_hotkey(i, spec)
        delete = QPushButton(tr("删除"), row)
        delete.clicked.connect(lambda _c=False, i=item["id"]: self._delete(i))
        line.addWidget(play)
        line.addWidget(name, 1)
        line.addWidget(bar)
        line.addWidget(vol)
        line.addWidget(key)
        for text, step, tip in (("▲", -1, tr("上移")), ("▼", 1, tr("下移"))):
            arrow = QPushButton(text, row)
            arrow.setFixedWidth(34)
            arrow.setToolTip(tip)
            arrow.clicked.connect(lambda _c=False, i=item["id"], d=step: self._move(i, d))
            line.addWidget(arrow)
        line.addWidget(delete)
        return row

    @staticmethod
    def _paint_volume(button: QPushButton, volume: float) -> None:
        pct = round(soundpad.clamp_volume(volume) * 100)
        button.setText(f"🔊 {pct}%")
        button.setStyleSheet("" if pct == 100 else "color: #ffb454;")      # 调过的显眼一点

    def _volume_popup(self, ident: str, button: QPushButton) -> None:
        items = self.ctx.settings.soundpad_items
        item = soundpad.find(items, ident)
        if item is None:
            return

        def changed(v: float) -> None:
            item["volume"] = soundpad.clamp_volume(v)
            self._paint_volume(button, item["volume"])
            self._store(items)

        pop = VolumePopup(item["name"], item.get("volume", 1.0), changed,
                          lambda: self.ctx.bridge.post("sound_play", {"id": ident}), self)
        pop.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        pop.adjustSize()
        pop.move(button.mapToGlobal(button.rect().bottomLeft()))
        pop.show()

    def _move(self, ident: str, step: int) -> None:
        items = self.ctx.settings.soundpad_items
        moved = soundpad.move(items, ident, step)
        if moved is not items:
            self._store(moved)
            self.rebuild()

    # ---------- 播放进度（▶ 变 ⏸、进度条） ----------
    def _tick(self) -> None:
        pad = self.ctx.soundpad() if self.ctx.soundpad is not None else None
        for ident, (play, bar) in self.live.items():
            state, frac = pad.state(ident) if pad is not None else ("idle", 0.0)
            shown = (state, round(frac * 1000))
            if self._shown_state.get(ident) == shown:
                continue
            self._shown_state[ident] = shown
            if play.isEnabled():
                play.setText("⏸" if state == "playing" else "▶")
            bar.setValue(shown[1])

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
