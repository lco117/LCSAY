"""底部播放条、各处的试听按钮、播放设备下拉。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QEnterEvent, QWheelEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ...audio import list_output_devices
from ...i18n import tr
from .. import icons
from ..context import AppContext
from ..theme import current_tokens
from ..widgets.controls import Combo
from .common import icon_button

if TYPE_CHECKING:
    from ...playback import Player

#: (显示的名字, 取音频)
Clip = tuple[str, Callable[[], "np.ndarray | None"]]

PLAY_POLL_MS = 100
VOLUME_HIDE_MS = 300
DEVICE_W = 150


def output_combo(ctx: AppContext, parent: QWidget | None = None) -> Combo:
    """播放设备下拉：第一项跟随系统默认，选了就记住。"""
    combo = Combo(parent)
    combo.setToolTip(tr("回放用哪个播放设备"))
    combo.setAccessibleName(tr("播放设备"))
    fill_output_combo(ctx, combo)

    def chosen(_index: int) -> None:
        name = str(combo.currentData() or "")
        if name != ctx.settings.playback_device:
            ctx.settings.playback_device = name
            ctx.schedule_save()
            ctx.settings_changed.emit("playback_device")

    combo.currentIndexChanged.connect(chosen)
    return combo


def fill_output_combo(ctx: AppContext, combo: Combo) -> None:
    wanted = ctx.settings.playback_device
    names = [d["name"] for d in list_output_devices()]
    if wanted and wanted not in names:
        names.append(wanted)                    # 拔掉的设备也留着，插回来还是它
    combo.blockSignals(True)
    combo.clear()
    combo.addItem(tr("跟随系统默认"), "")
    for name in names:
        combo.addItem(name, name)
    combo.setCurrentIndex(max(0, combo.findData(wanted)))
    combo.blockSignals(False)


class VolumeButton(QToolButton):
    """音量图标：鼠标放上去弹出竖着的滑条，点一下静音 / 还原。"""

    changed = Signal(float)

    def __init__(self, value: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAutoRaise(True)
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(tr("音量"))
        self._before = value or 1.0
        self._hide = QTimer(self)
        self._hide.setSingleShot(True)
        self._hide.setInterval(VOLUME_HIDE_MS)
        self._hide.timeout.connect(self._close_popup)
        self.popup: QFrame | None = None
        self.slider = QSlider(Qt.Orientation.Vertical)
        self.slider.setRange(0, 100)
        self.slider.setValue(round(value * 100))
        self.slider.setFixedHeight(96)
        self.slider.valueChanged.connect(self._moved)
        self.clicked.connect(self._toggle_mute)
        self._icon()

    def _icon(self) -> None:
        name = "speaker" if self.slider.value() else "speaker_off"
        self.setIcon(icons.icon(name, current_tokens().dim, 16))

    def _moved(self, value: int) -> None:
        self._icon()
        self.changed.emit(value / 100)

    def _toggle_mute(self) -> None:
        if self.slider.value():
            self._before = self.slider.value() / 100
            self.slider.setValue(0)
        else:
            self.slider.setValue(round(self._before * 100))

    def _open_popup(self) -> None:
        self._hide.stop()
        host = self.window()
        if self.popup is None:
            self.popup = _VolumePopup(self, host)
        popup = self.popup
        popup.adjustSize()
        at = self.mapTo(host, QPoint((self.width() - popup.width()) // 2, -popup.height() + 2))
        popup.move(at)
        popup.show()
        popup.raise_()

    def _close_popup(self) -> None:
        if self.slider.isSliderDown():
            self._hide.start()
        elif self.popup is not None:
            self.popup.hide()

    def enterEvent(self, event: QEnterEvent) -> None:
        self._open_popup()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hide.start()
        super().leaveEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        self.slider.setValue(self.slider.value() + (5 if event.angleDelta().y() > 0 else -5))

    def hideEvent(self, event) -> None:
        if self.popup is not None:
            self.popup.hide()
        super().hideEvent(event)


class _VolumePopup(QFrame):
    def __init__(self, owner: VolumeButton, parent: QWidget) -> None:
        super().__init__(parent)
        self.owner = owner
        self.setProperty("role", "popover")
        column = QVBoxLayout(self)
        column.setContentsMargins(6, 8, 6, 8)
        column.addWidget(owner.slider, 0, Qt.AlignmentFlag.AlignHCenter)
        self.setFixedWidth(34)

    def enterEvent(self, event: QEnterEvent) -> None:
        self.owner._hide.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.owner._hide.start()
        super().leaveEvent(event)


class PlayerBar(QFrame):
    """底部播放条：放一段或连续放一串；没在放就整条收起。"""

    playing_changed = Signal(object)        # 正在放的那一项的键（None = 停了）
    state_changed = Signal()                # 开始、暂停、继续、停止：试听按钮换图标

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.current: object = None
        self.owner: object = None           # 连续播放时整串归谁
        self.setProperty("role", "player")
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 6, 12, 6)
        row.setSpacing(10)
        self.toggle = icon_button("pause", tr("暂停"), self)
        self.toggle.clicked.connect(self.toggle_pause)
        row.addWidget(self.toggle)
        self.who = QLabel("", self)
        row.addWidget(self.who)
        self.progress = QProgressBar(self)
        self.progress.setRange(0, 1000)
        self.progress.setFixedHeight(6)
        row.addWidget(self.progress, 1)
        self.stop_button = QToolButton(self)
        self.stop_button.setProperty("kind", "stop")
        self.stop_button.setFixedSize(28, 28)
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.setToolTip(tr("停止"))
        self.stop_button.setAccessibleName(tr("停止"))
        self.stop_button.setIcon(icons.icon("stop", "#ffffff", 14, 3.5))
        self.stop_button.clicked.connect(self.stop)
        row.addWidget(self.stop_button)
        self.time = QLabel("", self)
        self.time.setProperty("role", "dim")
        row.addWidget(self.time)
        self.volume = VolumeButton(ctx.settings.playback_volume, self)
        self.volume.changed.connect(self._set_volume)
        row.addWidget(self.volume)
        self.device = output_combo(ctx, self)
        self.device.setFixedWidth(DEVICE_W)
        row.addWidget(self.device)
        ctx.settings_changed.connect(self._on_setting)
        self._queue: list[tuple[object, Clip]] = []
        self.timer = QTimer(self)
        self.timer.setInterval(PLAY_POLL_MS)
        self.timer.timeout.connect(self._tick)
        self.hide()

    @property
    def player(self) -> Player | None:
        return getattr(self.ctx.engine, "player", None)

    @property
    def paused(self) -> bool:
        player = self.player
        return player is not None and player.paused

    def is_current(self, key: object) -> bool:
        return key is not None and key in (self.current, self.owner)

    def press(self, key: object, start: Callable[[], None]) -> None:
        """试听按钮按下：放的就是自己则暂停 / 继续，否则从头放。"""
        if self.is_current(key):
            self.toggle_pause()
        else:
            start()

    def play(self, clips: Sequence[tuple[object, Clip]], owner: object = None) -> None:
        """打断正在放的，改放这一串。取不到音频的跳过。"""
        self._queue = list(clips)
        self.owner = owner
        if not self._next():
            self.stop()
            self.ctx.flash(tr("没有可以回放的录音"))

    def _next(self) -> bool:
        player = self.player
        while self._queue and player is not None:
            key, (label, load) = self._queue.pop(0)
            pcm = load()
            if pcm is None or not len(pcm):
                continue
            player.device = self.ctx.settings.playback_device
            player.volume = self.ctx.settings.playback_volume
            if not player.play(pcm):
                self.ctx.flash(tr("打开播放设备失败"))
                return False
            self.current = key
            self.who.setText(label)
            self.show()
            self.timer.start()
            self._sync_toggle()
            self.playing_changed.emit(key)
            self.state_changed.emit()
            return True
        return False

    def toggle_pause(self) -> None:
        player = self.player
        if player is None or not player.playing:
            return
        if player.paused:
            player.resume()
        else:
            player.pause()
        self._sync_toggle()
        self.state_changed.emit()

    def _sync_toggle(self) -> None:
        paused = self.paused
        tip = tr("继续") if paused else tr("暂停")
        self.toggle.setIcon(icons.icon("play" if paused else "pause", current_tokens().dim, 16))
        self.toggle.setToolTip(tip)
        self.toggle.setAccessibleName(tip)

    def _set_volume(self, value: float) -> None:
        self.ctx.settings.playback_volume = value
        self.ctx.schedule_save()
        if self.player is not None:
            self.player.volume = value

    def _on_setting(self, key: str) -> None:
        if key != "playback_device":
            return
        fill_output_combo(self.ctx, self.device)
        player = self.player
        if player is not None and not player.set_device(self.ctx.settings.playback_device):
            self.ctx.flash(tr("打开播放设备失败"))
            self.stop()

    def _tick(self) -> None:
        player = self.player
        if player is None:
            self.stop()
            return
        total = max(0.001, player.duration)
        self.progress.setValue(round(min(1.0, player.position / total) * 1000))
        self.time.setText(f"{player.position:.1f} / {player.duration:.1f} s")
        if not player.playing and not self._next():
            self.stop()

    def stop(self) -> None:
        self._queue = []
        self.current = self.owner = None
        self.timer.stop()
        player = self.player
        if player is not None:
            player.stop()
        self.hide()
        self.playing_changed.emit(None)
        self.state_changed.emit()


class PlayButton(QToolButton):
    """试听按钮：自己那段在放时变成两条竖杠。列表重画出来的新按钮也认得状态。"""

    def __init__(self, bar: PlayerBar, key: object, start: Callable[[], None], tip: str,
                 parent: QWidget | None = None, idle: str = "play") -> None:
        super().__init__(parent)
        self.bar, self.key, self.idle, self.tip = bar, key, idle, tip
        self.setAutoRaise(True)
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.shown_icon = ""
        self.clicked.connect(lambda: bar.press(key, start))
        bar.state_changed.connect(self.sync)
        self.sync()

    def sync(self) -> None:
        playing = self.bar.is_current(self.key) and not self.bar.paused
        self.shown_icon = "pause" if playing else self.idle
        tip = tr("暂停") if playing else self.tip
        self.setIcon(icons.icon(self.shown_icon, current_tokens().dim, 16))
        self.setToolTip(tip)
        self.setAccessibleName(tip)
