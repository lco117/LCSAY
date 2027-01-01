"""记录设置：记不记、存不存录音、保留多久。"""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QTimer, Signal
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ... import recordings
from ...i18n import tr
from ...squeeze import SqueezeTask, left_text
from .. import consent
from ..forms import Card, FormBuilder, hbox
from ..widgets.room_card import RoomCard
from .common import ScrollBody, icon_button, size_label
from .hub import Hub


class SetupView(QWidget):
    back = Signal()

    def __init__(self, hub: Hub, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub = hub
        ctx = hub.ctx
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        head = QHBoxLayout()
        back = icon_button("back", tr("返回会话列表"), self)
        back.clicked.connect(self.back)
        head.addWidget(back)
        title = QLabel(tr("记录设置"), self)
        title.setProperty("role", "h1")
        head.addWidget(title)
        head.addStretch(1)
        column.addLayout(head)
        scroll = self.area = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = ScrollBody(scroll)
        body = QVBoxLayout(inner)
        body.setContentsMargins(0, 0, 8, 0)
        body.setSpacing(14)
        scroll.setWidget(inner)
        column.addWidget(scroll, 1)

        record = Card("会话历史", "每次启动算一场会话。麦克风和扬声器通道的识别结果会记下来，图像识别不记。", parent=inner)  # noqa: E501
        form = FormBuilder(ctx, record.grid, record)
        form.check("history_enabled", "记录会话历史")
        form.check("history_audio", "保存每句录音（用于回放）",
                   on_change=lambda on: consent.guard(ctx, consent.AUDIO, bool(on)))
        form.check("history_audio_self", "也保存我自己的声音")
        form.check("history_photos", "聊天记录里插入那时候拍的 VRChat 照片",
                   on_change=lambda _on: self._photos_changed())
        start = record.grid.count()
        form.hint("只读取这个文件夹里的照片，不改动、不上传：{path}", path=str(hub.book.root),
                  more="会显示：在 VRChat 里用相机拍的照片。拍的时候要开着 LCSAY，而且那次打开期间至少识别到一句话。改过文件名的认不出来。\n按 F12 用 Steam 截的图存在另一个文件夹里，打开这一项后，下面会多一个开关可以选。\n导出会话时不带照片；存成网页、做成图片时，你勾了才放进去。")  # noqa: E501
        form.check("history_photos_steam", "也显示按 F12 用 Steam 截的图",
                   tip="只读 VRChat 这一个游戏的截图，别的游戏的不读。拍的时候同样要开着 LCSAY。",
                   on_change=lambda _on: self._photos_changed())
        self._photo_rows = form.widgets_since(start)
        start = record.grid.count()
        steam = "\n".join(map(str, hub.steam_book.folders))
        if steam:
            form.hint("只读取这个文件夹里的照片，不改动、不上传：{path}", path=steam)
        else:
            form.hint("没找到 Steam 存 VRChat 截图的文件夹。")
        self._steam_rows = form.widgets_since(start)
        self._show_photo_rows()
        form.spin("history_keep_days", "录音保留天数（0 = 永久）", 0, 3650, 1)
        form.spin("history_max_gb", "录音容量上限 GB", 0.1, 200.0, 0.5)
        form.combo("history_audio_format", "录音格式",
                   [(f.key, tr("{name} · 每小时约 {size} MB", name=f.label,
                               size=f"{f.mb_per_hour:g}"))
                    for f in recordings.FORMATS.values()],
                   on_change=lambda _key: self.refresh_squeeze(), translate=False, width=260)
        form.hint("按说话的声音满一小时算，停顿不存。改了只影响之后的录音。",
                  more="Opus：小，压过之后认人几乎不受影响，浏览器和常见播放器都能放。\nMP3：什么播放器都能放，但用这些录音重新识别说话人、手动标人时更容易认错。\nFLAC、WAV：音质没有损失，以后想重新识别文字选它们。")
        self.squeeze_btn = QPushButton(record)
        self.squeeze_btn.clicked.connect(self._squeeze_clicked)
        self.squeeze_note = QLabel("", record)
        self.squeeze_note.setProperty("role", "hint")
        self.squeeze_note.setWordWrap(True)
        self.squeeze_row = QWidget(record)
        self.pause_btn = QPushButton(record)
        self.pause_btn.clicked.connect(self._pause_clicked)
        self.stop_btn = QPushButton(tr("停止"), record)
        self.stop_btn.clicked.connect(self._stop_clicked)
        self.squeeze_row.setLayout(hbox(self.squeeze_btn, self.pause_btn, self.stop_btn, -1))
        self.squeeze_bar = QProgressBar(record)
        self.squeeze_bar.setRange(0, 1000)
        self.squeeze_bar.setTextVisible(False)
        self.squeeze_bar.setFixedHeight(6)
        form.add_full(self.squeeze_row)
        form.add_full(self.squeeze_bar)
        form.add_full(self.squeeze_note)
        self._squeeze_tick = QTimer(self)
        self._squeeze_tick.setInterval(400)
        self._squeeze_tick.timeout.connect(self._squeeze_progress)
        task = ctx.squeezing
        if task is not None and not task.finished:           # 压到一半换了语言，页面重建过
            self._watch(task)
        else:
            self.refresh_squeeze()
        form.spin("unnamed_voices_keep_days", "没起名的声音保留天数（0 = 不自动清）", 0, 3650, 1)
        form.hint("过期录音自动清理，文字记录不删。",
                  more='超出天数或容量的录音在下次启动或继续录制时清理，文字记录不删；收藏的会话不清理。回放时扬声器通道会暂时静音，免得把回放又认一遍。')
        body.addWidget(record)
        self.rooms = RoomCard(ctx, inner)
        body.addWidget(self.rooms)

        moved = Card("说话人识别", "已移到「扬声器通道」页。", parent=inner)
        self.moved_btn = QPushButton(tr("前往扬声器通道"), moved)
        self.moved_btn.clicked.connect(lambda: ctx.navigate.emit("speaker/voice_id"))
        holder = QWidget(moved)
        holder.setLayout(hbox(self.moved_btn, -1))
        moved.grid.addWidget(holder, 0, 0, 1, 2)
        body.addWidget(moved)
        body.addStretch(1)

    # ---------- 压缩旧录音 ----------
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh_squeeze()

    def _task(self) -> SqueezeTask | None:
        """正在压（或暂停着）的那一次。"""
        task = self.hub.ctx.squeezing
        return task if task is not None and self._squeeze_tick.isActive() else None

    def refresh_squeeze(self) -> None:
        if self._task() is not None:
            return
        fmt = recordings.FORMATS[self.hub.ctx.settings.history_audio_format]
        for widget in (self.squeeze_row, self.squeeze_note):
            widget.setVisible(bool(recordings.sources(fmt.key)))
        self.squeeze_btn.show()
        for extra in (self.pause_btn, self.stop_btn, self.squeeze_bar):
            extra.hide()
        store = self.hub.store
        count, size, _seconds = store.squeezable(fmt.key) if store is not None else (0, 0, 0.0)
        self.squeeze_btn.setText(tr("把旧录音压缩成 {fmt}…", fmt=fmt.label))
        self.squeeze_btn.setEnabled(count > 0)
        self.squeeze_note.setText(
            tr("{n} 句能压缩，现在占 {size}", n=count, size=size_label(size)) if count
            else tr("没有能压缩的旧录音"))

    def _squeeze_clicked(self) -> None:
        host, store = self.hub.ctx.host, self.hub.store
        if host is None or store is None:
            return
        fmt = recordings.FORMATS[self.hub.ctx.settings.history_audio_format]
        count, size, seconds = store.squeezable(fmt.key)
        if not count:
            self.refresh_squeeze()
            return
        after = seconds / 3600 * fmt.mb_per_hour * 1e6
        text = tr("共 {n} 句，现在占 {size}，压完约 {after}。收藏的会话也会压缩。",
                  n=count, size=size_label(size), after=size_label(after))
        text += "\n" + (tr("音质不变。") if fmt.key == "flac"
                        else tr("每句核对过才删掉原来的文件，删了就变不回原来的音质。"))
        text += "\n" + tr("在后台慢慢压，不影响说话和翻译，随时能暂停；关掉软件也没事，下次接着压。")  # noqa: E501
        if fmt.container == "MP3":
            text += "\n" + tr("压成 MP3 后，再用这些录音重新识别说话人会更容易认错；在意的话先把格式改成 Opus。")  # noqa: E501

        def done(value: object) -> None:
            if value:
                self.start_squeeze(fmt.key)

        host.choice(tr("把旧录音压缩成 {fmt}？", fmt=fmt.label), text,
                    [("开始压缩", True, "primary"), ("取消", False, "")], on_done=done)

    def start_squeeze(self, fmt: str) -> None:
        task = self.hub.squeeze(fmt)
        if task is None:
            return
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(task.stop)
        self._watch(task)

    def _watch(self, task: SqueezeTask) -> None:
        for widget in (self.squeeze_row, self.squeeze_note, self.squeeze_bar,
                       self.pause_btn, self.stop_btn):
            widget.show()
        self.squeeze_btn.hide()
        self.stop_btn.setEnabled(not task.stopping)
        self.pause_btn.setEnabled(not task.stopping)
        self._squeeze_tick.start()
        self._squeeze_progress()

    def _pause_clicked(self) -> None:
        task = self._task()
        if task is not None:
            (task.resume if task.paused else task.pause)()
            self._squeeze_progress()

    def _stop_clicked(self) -> None:
        task = self._task()
        if task is not None:
            task.stop()
            self.stop_btn.setEnabled(False)
            self.pause_btn.setEnabled(False)

    def _squeeze_progress(self) -> None:
        task = self.hub.ctx.squeezing
        if task is None:
            return
        if task.result is not None:
            self._squeeze_tick.stop()
            self._squeeze_done(task)
            return
        part = task.fraction()
        self.squeeze_bar.setValue(round(part * 1000))
        self.pause_btn.setText(tr("继续") if task.paused else tr("暂停"))
        percent = int(part * 100)
        self.squeeze_note.setText(
            tr("已暂停 · {n}%", n=percent) if task.paused
            else tr("正在压缩 · {n}% · {left}", n=percent, left=left_text(task.remaining())))

    def _squeeze_done(self, task: SqueezeTask) -> None:
        out = task.result
        assert out is not None
        if task.error:
            text = tr("压缩失败：{err}", err=task.error[:80])
        else:
            text = tr("压缩了 {n} 句，省下 {size}", n=out.done, size=size_label(out.freed))
            if out.kept:
                text += tr("；{n} 句读不了或压不小，没动", n=out.kept)
        self.hub.ctx.flash(text)
        self.refresh_squeeze()

    def to_top(self) -> None:
        """从别处跳过来时：记录开关在最上面。"""
        self.area.verticalScrollBar().setValue(0)

    def _photos_changed(self) -> None:
        self._show_photo_rows()
        self.hub.changed.emit()

    def _show_photo_rows(self) -> None:
        """开关没开时，只留开关和第一行说明；读哪个文件夹打开前就看得到。"""
        s = self.hub.ctx.settings
        for widget in self._photo_rows[1:]:
            widget.setVisible(s.history_photos)
        for widget in self._steam_rows:
            widget.setVisible(s.history_photos and s.history_photos_steam)
