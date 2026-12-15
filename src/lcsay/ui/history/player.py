"""底部播放条、各处的试听按钮、播放设备下拉。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QEnterEvent, QPainter, QWheelEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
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


def output_combo(ctx: AppContext, parent: QWidget | None = None) -> Combo:
    """播放设备下拉：第一项跟随系统默认，选了就记住。"""
    combo = Combo(parent)
    combo.setToolTip(tr("回放和麦克风试听用哪个播放设备"))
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
        self.popup: _VolumePopup | None = None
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
        if self.popup is not None:
            self.popup.number.setText(str(value))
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
        column.setContentsMargins(4, 6, 4, 8)
        column.setSpacing(4)
        self.number = QLabel(str(owner.slider.value()), self)
        self.number.setProperty("role", "hint")
        column.addWidget(self.number, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addWidget(owner.slider, 0, Qt.AlignmentFlag.AlignHCenter)
        self.setFixedWidth(34)

    def enterEvent(self, event: QEnterEvent) -> None:
        self.owner._hide.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.owner._hide.start()
        super().leaveEvent(event)


class SeekBar(QWidget):
    """播放进度条：点哪儿从哪儿放，可以拖；鼠标放上去变粗并显示那一处的时间。"""

    seek_requested = Signal(float)          # 0~1 的位置

    HIT_H = 18                              # 好点中的高度；画出来的条细一点

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._value = 0                     # 0~1000
        self.duration = 0.0                 # 秒，只用来在悬浮时显示时间
        self._hover: float | None = None    # 鼠标所在位置 0~1
        self.setMouseTracking(True)
        self.setFixedHeight(self.HIT_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(tr("播放进度，点一下跳到那里"))

    def value(self) -> int:
        return self._value

    def setValue(self, value: int) -> None:
        value = max(0, min(1000, int(value)))
        if value != self._value:
            self._value = value
            self.update()

    def _ratio(self, event) -> float:
        return max(0.0, min(1.0, event.position().x() / max(1.0, float(self.width()))))

    def _show_time(self, ratio: float) -> None:
        seconds = ratio * self.duration
        self.setToolTip(f"{int(seconds // 60)}:{seconds % 60:05.2f}" if self.duration else "")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._hover = self._ratio(event)
            self.seek_requested.emit(self._hover)
            self.update()

    def mouseMoveEvent(self, event) -> None:
        self._hover = ratio = self._ratio(event)
        self._show_time(ratio)
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.seek_requested.emit(ratio)
        self.update()

    def leaveEvent(self, event) -> None:
        self._hover = None
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        hover = self._hover
        hovering = hover is not None
        height = 8.0 if hovering else 5.0
        bar = QRectF(0, (self.height() - height) / 2, self.width(), height)
        painter.setBrush(QColor(t.track))
        painter.drawRoundedRect(bar, height / 2, height / 2)
        if hovering:                        # 鼠标指到的位置之前先淡淡铺一层，看得出点下去会到哪
            ghost = QColor(t.accent)
            ghost.setAlpha(70)
            painter.setBrush(ghost)
            painter.drawRoundedRect(QRectF(0, bar.top(), bar.width() * (hover or 0.0), height),
                                    height / 2, height / 2)
        done = bar.width() * self._value / 1000.0
        if done > 0:
            painter.setBrush(QColor(t.accent))
            painter.drawRoundedRect(QRectF(0, bar.top(), max(height, done), height),
                                    height / 2, height / 2)
        if hovering:
            x = bar.width() * (hover or 0.0)
            painter.setBrush(QColor(t.text))
            painter.drawEllipse(QRectF(x - 5, self.height() / 2 - 5, 10, 10))
        painter.end()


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
        self.progress = SeekBar(self)
        self.progress.seek_requested.connect(self._seek)
        row.addWidget(self.progress, 1)
        self.time = QLabel("", self)
        self.time.setProperty("role", "dim")
        row.addWidget(self.time)
        self.volume = VolumeButton(ctx.settings.playback_volume, self)
        self.volume.changed.connect(self._set_volume)
        row.addWidget(self.volume)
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
            self.who.setVisible(bool(label))
            self._show_progress(player)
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

    def _seek(self, ratio: float) -> None:
        player = self.player
        if player is not None and player.playing:
            player.seek(ratio * player.duration)
            self._show_progress(player)

    def _show_progress(self, player) -> None:
        total = max(0.001, player.duration)
        self.progress.duration = player.duration
        self.progress.setValue(round(min(1.0, player.position / total) * 1000))
        self.time.setText(f"{player.position:.2f} / {player.duration:.2f} s")

    def _set_volume(self, value: float) -> None:
        self.ctx.settings.playback_volume = value
        self.ctx.schedule_save()
        if self.player is not None:
            self.player.volume = value

    def _on_setting(self, key: str) -> None:
        if key != "playback_device":
            return
        player = self.player
        if player is not None and not player.set_device(self.ctx.settings.playback_device):
            self.ctx.flash(tr("打开播放设备失败"))
            self.stop()

    def _tick(self) -> None:
        player = self.player
        if player is None:
            self.stop()
            return
        self._show_progress(player)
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
