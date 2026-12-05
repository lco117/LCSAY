"""扬声器通道「监听哪个设备」：下拉框和一个放测试音的按钮，设备下拉框首页与扬声器通道页共用。"""

from __future__ import annotations

import logging

import numpy as np
from PySide6.QtCore import QObject, QTimer, Slot
from PySide6.QtWidgets import QPushButton, QWidget

from ...audio import list_output_devices
from ...i18n import tr
from ...playback import RATE, Player
from ..context import AppContext
from .controls import Combo

log = logging.getLogger("ui.speaker")

TONE_HZ = 440.0
TONE_S = 0.8
TONE_GAIN = 0.12                # 够听见、不吓人
TONE_FADE_S = 0.08
#: 声卡缓冲里的尾巴放完再关流
TONE_CLOSE_MS = int(TONE_S * 1000) + 400


def test_tone() -> np.ndarray:
    """一小段淡入淡出的正弦波。"""
    t = np.arange(int(RATE * TONE_S)) / RATE
    envelope = np.minimum(1.0, np.minimum(t, TONE_S - t) / TONE_FADE_S)
    return (np.sin(2 * np.pi * TONE_HZ * t) * envelope * TONE_GAIN).astype(np.float32)


def output_for_capture(name: str) -> str:
    """采集设备（回环）对应的播放设备名；自动或对不上时返回空串（系统默认）。"""
    wanted = (name or "").replace("[Loopback]", "").strip()
    if not wanted:
        return ""
    for device in list_output_devices():
        other = device["name"].strip()          # MME 的名字只有前 31 个字符
        if other and (wanted.startswith(other) or other.startswith(wanted)):
            return device["name"]
    return ""


def fill_speaker_combo(ctx: AppContext, combo: Combo) -> str:
    """默认的 WASAPI 回环排第一（自动），其余回环与混音设备跟在后面。返回默认输出名。"""
    try:
        from ...audio_loop import default_output_name, list_loopback_devices, list_mix_devices

        default_name = default_output_name()
        devices = list_loopback_devices() + list_mix_devices()
    except Exception as exc:                    # noqa: BLE001
        devices, default_name = [], ""
        log.info("探测扬声器设备失败：%s", exc)
    names: list[str] = []
    for device in devices:
        if device.name not in names:
            names.append(device.name)
    wanted = (ctx.settings.speaker_device_name or "").strip()
    combo.blockSignals(True)
    combo.clear()
    combo.addItem(tr("（自动：跟随默认播放设备）"), "")
    for name in names:
        combo.addItem(name, name)
    combo.setCurrentIndex(max(0, combo.findData(wanted)) if wanted in names else 0)
    combo.blockSignals(False)
    return default_name


class _Follow(QObject):
    """别处改了设备，下拉框跟着刷新。挂在下拉框下面，一起销毁时连接由 Qt 自己断开。"""

    def __init__(self, ctx: AppContext, combo: Combo) -> None:
        super().__init__(combo)
        self.ctx, self.combo = ctx, combo
        ctx.settings_changed.connect(self.changed)

    @Slot(str)
    def changed(self, key: str) -> None:
        if (key == "speaker_device_name"
                and self.combo.currentData() != self.ctx.settings.speaker_device_name):
            fill_speaker_combo(self.ctx, self.combo)


def speaker_combo(ctx: AppContext, parent: QWidget, combo: Combo | None = None) -> Combo:
    """选了就记住；正在监听的话换到新设备上接着听。别处改了这里跟着刷新。"""
    combo = Combo(parent) if combo is None else combo
    combo.setAccessibleName(tr("监听设备"))
    fill_speaker_combo(ctx, combo)

    def chosen(_index: int) -> None:
        s = ctx.settings
        s.speaker_device_name = str(combo.currentData() or "")
        s.speaker_device_index = -1
        ctx.schedule_save()
        ctx.settings_changed.emit("speaker_device_name")
        ctx.flash(tr("扬声器设备已切换：{name}").format(name=s.speaker_device_name or tr("自动")))
        if ctx.speaker is not None:
            ctx.speaker.restart()

    combo.currentIndexChanged.connect(chosen)
    _Follow(ctx, combo)
    return combo


class ToneButton(QPushButton):
    """往正在监听的那个设备放一声提示音，听得到就说明选对了。"""

    def __init__(self, ctx: AppContext, parent: QWidget, player: Player | None = None) -> None:
        super().__init__(tr("测试声音"), parent)
        self.ctx = ctx
        self.player = player or Player()
        self.setToolTip(tr("往监听的设备放一声轻柔的提示音"))
        self._close = QTimer(self)
        self._close.setSingleShot(True)
        self._close.setInterval(TONE_CLOSE_MS)
        self._close.timeout.connect(self.player.stop)
        self.clicked.connect(self.play)

    def play(self) -> None:
        self.player.device = output_for_capture(self.ctx.settings.speaker_device_name)
        if self.player.play(test_tone()):
            self._close.start()
        else:
            self.ctx.flash(tr("打开播放设备失败"))
