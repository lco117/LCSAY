"""扬声器通道「监听哪个设备」：下拉框和一个放测试音的按钮，设备下拉框首页与扬声器通道页共用。

扫声卡要几百毫秒，放在后台线程里：下拉框先摆上次扫到的列表，扫完有变化才换。
"""

from __future__ import annotations

import logging
import threading

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal, Slot
from PySide6.QtWidgets import QPushButton, QWidget

from ...audio import list_output_devices
from ...audio_process import split_apps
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
#: 多久看一眼后台扫描完了没有
SCAN_POLL_MS = 30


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


def _probe() -> tuple[str, list[str]]:
    """(默认输出名, 去重后的设备名)。在后台线程里跑，不碰任何控件。"""
    try:
        from ...audio_loop import scan_devices

        default_name, devices = scan_devices()
    except Exception as exc:                    # noqa: BLE001
        log.info("探测扬声器设备失败：%s", exc)
        return "", []
    return default_name, list(dict.fromkeys(device.name for device in devices))


class DeviceScan(QObject):
    """全部设备下拉框共用的扫描结果，挂在 `AppContext` 下面。`changed()`：扫完一轮。

    后台线程只往列表里放结果，由界面线程的定时器来取：线程不碰 Qt 对象，
    扫到一半上下文被销毁也不会出事。
    """

    changed = Signal()

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.default_name = ""
        self.names: list[str] = []
        self.done = False                       # 扫完过至少一轮
        self._thread: threading.Thread | None = None
        self._box: list[tuple[str, list[str]]] = []
        self._again = False
        self._timer = QTimer(self)
        self._timer.setInterval(SCAN_POLL_MS)
        self._timer.timeout.connect(self._poll)

    @property
    def busy(self) -> bool:
        return self._thread is not None

    def request(self, again: bool = False) -> None:
        """扫一轮。正在扫就不另起；`again`：这一轮完了再扫一次（用户点了刷新）。"""
        if self._thread is not None:
            self._again = self._again or again
            return
        box: list[tuple[str, list[str]]] = []
        self._box = box
        self._thread = threading.Thread(target=lambda: box.append(_probe()),
                                        name="speaker-scan", daemon=True)
        self._thread.start()
        self._timer.start()

    @Slot()
    def _poll(self) -> None:
        if self._thread is None or self._thread.is_alive():
            return
        self._thread = None
        self._timer.stop()
        if self._box:
            self.default_name, self.names = self._box[0]
            self.done = True
            self.changed.emit()
        if self._again:
            self._again = False
            self.request()


def device_scan(ctx: AppContext) -> DeviceScan:
    """这个上下文的扫描器；第一次要的时候建好并开扫。"""
    scan = ctx.findChild(DeviceScan)
    if scan is None:
        scan = DeviceScan(ctx)
        scan.request()
    return scan


PROCESS_ITEM = "\0process"


def app_label(exe: str) -> str:
    """显示用的程序名；设置里存了几个程序时用 + 连起来。"""
    return " + ".join(name[:-4] if name.lower().endswith(".exe") else name
                      for name in split_apps(exe))


def fill_speaker_combo(ctx: AppContext, combo: Combo) -> None:
    """按手头的扫描结果摆下拉框（不扫声卡）。默认的 WASAPI 回环排第一（自动）。"""
    scan = device_scan(ctx)
    wanted = (ctx.settings.speaker_device_name or "").strip()
    names = list(scan.names)
    if wanted and not scan.done:                # 还没扫完：先照着存的名字显示
        names = [wanted]
    items = [(tr("（自动：跟随默认播放设备）"), ""), *((name, name) for name in names)]
    index = names.index(wanted) + 1 if wanted in names else 0
    only = ctx.settings.speaker_process
    if only:                                    # 正在只听某个程序：照实显示，选设备就切回整个系统
        items = [(tr("只听 {name}", name=app_label(only)), PROCESS_ITEM), *items]
        index = 0
    combo.blockSignals(True)
    if [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())] != items:
        combo.clear()                           # 没变就不动：展开着的列表不会闪
        for label, value in items:
            combo.addItem(label, value)
    combo.setCurrentIndex(index)
    combo.blockSignals(False)


class _Follow(QObject):
    """扫到新结果、别处改了设备，下拉框跟着刷新。挂在下拉框下面，一起销毁时连接由 Qt 自己断开。"""

    def __init__(self, ctx: AppContext, combo: Combo) -> None:
        super().__init__(combo)
        self.ctx, self.combo = ctx, combo
        ctx.settings_changed.connect(self.changed)
        device_scan(ctx).changed.connect(self.refill)

    @Slot()
    def refill(self) -> None:
        fill_speaker_combo(self.ctx, self.combo)

    @Slot(str)
    def changed(self, key: str) -> None:
        if key == "speaker_process":
            self.refill()
            return
        if (key == "speaker_device_name"
                and self.combo.currentData() != self.ctx.settings.speaker_device_name):
            self.refill()
            if self.combo.currentData() != self.ctx.settings.speaker_device_name:
                device_scan(self.ctx).request()         # 手头的列表里没有：重扫一遍


def speaker_combo(ctx: AppContext, parent: QWidget, combo: Combo | None = None) -> Combo:
    """选了就记住；正在监听的话换到新设备上接着听。别处改了这里跟着刷新。"""
    combo = Combo(parent) if combo is None else combo
    combo.setAccessibleName(tr("监听设备"))
    fill_speaker_combo(ctx, combo)

    def chosen(_index: int) -> None:
        s = ctx.settings
        if combo.currentData() == PROCESS_ITEM:
            return
        s.speaker_process = ""
        s.speaker_device_name = str(combo.currentData() or "")
        s.speaker_device_index = -1
        ctx.schedule_save()
        ctx.settings_changed.emit("speaker_device_name")
        ctx.settings_changed.emit("speaker_process")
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
