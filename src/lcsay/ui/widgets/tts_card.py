"""「朗读」卡片：开关、状态、监听、测试；声音和输出设备收在高级选项里。"""

from __future__ import annotations

import webbrowser

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from ... import tts_route, tts_voices
from ...hotkey import format_hotkey
from ...i18n import tr
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox
from .controls import Combo

CABLE_URL = "https://vb-audio.com/Cable/"


def _row(parent: QWidget, *items: QWidget | int) -> QWidget:
    holder = QWidget(parent)
    layout = hbox(*items)
    layout.setContentsMargins(0, 0, 0, 0)
    holder.setLayout(layout)
    return holder


def _hint(parent: QWidget, text: str = "") -> QLabel:
    label = QLabel(text, parent)
    label.setProperty("role", "hint")
    label.setWordWrap(True)
    return label


class TtsCard(Card):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__("朗读（TTS）", "把你说话的译文读出来，让对方听到。用系统自带语音，在本机合成。", parent=parent)  # noqa: E501
        self.ctx = ctx
        form = self.form = FormBuilder(ctx, self.grid, self)
        self.switch = form.check("tts_enabled", "启用朗读", on_change=lambda _on: self._enabled())
        start = self.grid.count()

        self.state = _hint(self)
        form.add_full(self.state)
        self.cable_btn = QPushButton(tr("下载 VB-CABLE"), self)
        self.cable_btn.clicked.connect(lambda: webbrowser.open(CABLE_URL))
        self.cable_row = _row(self, self.cable_btn, -1)
        form.add_full(self.cable_row)
        form.add_full(_hint(self, tr("用朗读时需要保持开麦，改用按键触发。")))
        self.trigger_btn = QPushButton(tr("改用按键触发"), self)
        self.trigger_btn.clicked.connect(self._use_hotkey)
        self.trigger_row = _row(self, self.trigger_btn, -1)
        form.add_full(self.trigger_row)

        form.check("tts_monitor", "自己也听得到（用上面「声音输出」的播放设备）")
        self.test_btn = QPushButton(tr("测试"), self)
        self.test_btn.clicked.connect(self._test)
        self.stop_btn = QPushButton(tr("停止朗读"), self)
        self.stop_btn.clicked.connect(self._stop)
        self.stop_hint = _hint(self)
        form.add_full(_row(self, self.test_btn, self.stop_btn, self.stop_hint, -1))
        self.more_btn = QPushButton(tr("高级选项"), self)
        self.more_btn.setProperty("kind", "ghost")
        self.more_btn.setCheckable(True)
        form.add_full(_row(self, self.more_btn, -1))
        self.body_widgets = form.widgets_since(start)

        start = self.grid.count()
        self.voice = Combo(self)
        self.voice.currentIndexChanged.connect(lambda _i: self._chosen(self.voice, "tts_voice"))
        form.add_row("声音", self.voice)
        self.output = Combo(self)
        self.output.currentIndexChanged.connect(lambda _i: self._chosen(self.output, "tts_output"))
        form.add_row("朗读输出到", self.output)
        form.check("tts_passthrough", "把我的麦克风一起送进去")
        form.add_full(_hint(self, tr("用调音软件自己混音的话，关掉这一项，原声不经过本软件、不增加延迟。")))  # noqa: E501
        form.spin("tts_rate", "语速", 0.5, 2.0, 0.1)
        form.spin("tts_volume", "朗读音量", 0.1, 1.0, 0.05)
        self.advanced_widgets = form.widgets_since(start)
        self.more_btn.toggled.connect(lambda _on: self._show_parts())

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        ctx.bridge.engine_event.connect(self._on_event)
        self.reload_choices()

    # ---------- 显示 ----------
    @property
    def service(self):
        return getattr(self.ctx.engine, "tts", None)

    def reload_choices(self) -> None:
        """下拉框重填（进页面时：语音和设备可能变过）。"""
        s = self.ctx.settings
        if s.tts_enabled:
            target = (s.target_lang or "").split("-")[0].lower()
            voices = [v for v in tts_voices.list_voices()
                      if v.lang.lower().startswith("zh" if target == "yue" else target)]
            self._fill(self.voice, tr("自动（按目标语言）"),
                       [(v.id, f"{v.name} ({v.lang})") for v in voices], s.tts_voice)
            names = [d["name"] for d in tts_route.wasapi_devices("output")]
            if s.tts_output and s.tts_output not in names:
                names.append(s.tts_output)
            self._fill(self.output, tr("自动（VB-CABLE）"), [(n, n) for n in names], s.tts_output)
        self._show_parts()

    def _fill(self, combo: Combo, first: str, items: list[tuple[str, str]], wanted: str) -> None:
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(first, "")
        for value, label in items:
            combo.addItem(label, value)
        combo.setCurrentIndex(max(0, combo.findData(wanted)))
        combo.blockSignals(False)

    def _show_parts(self) -> None:
        on = bool(self.ctx.settings.tts_enabled)
        for widget in self.body_widgets:
            widget.setVisible(on)
        for widget in self.advanced_widgets:
            widget.setVisible(on and self.more_btn.isChecked())
        self._tick()                            # 按状态出现的那几行再收一遍

    def _tick(self) -> None:
        s = self.ctx.settings
        if not s.tts_enabled:
            return
        service = self.service
        state, detail = service.status if service is not None else ("off", "")
        if state == "ok":
            text = tr("正在输出到「{name}」。VRChat 里把麦克风选成它对应的录音设备（VB-CABLE 就是「CABLE Output」）；本软件关掉后这一路没有声音。", name=detail)  # noqa: E501
        elif state == "no_cable" and not s.tts_output:
            text = tr("没找到虚拟声卡。装好 VB-CABLE（装完重启电脑），或在高级选项里指定输出设备。")
        elif state == "no_cable":
            text = tr("找不到输出设备「{name}」。", name=detail)
        elif state == "loop":
            text = tr("识别麦克风选的是虚拟声卡本身，朗读会被自己认回去。请把语音识别的麦克风换成真麦克风。")  # noqa: E501
        elif state == "error" and detail == "mic":
            text = tr("麦克风打不开或没有数据，正在重试。")
        elif state == "error":
            text = tr("音频设备打不开：{err}", err=detail)
        else:
            text = tr("正在准备…")
        self.state.setText(text)
        self.cable_row.setVisible(state == "no_cable" and not s.tts_output)
        self.trigger_row.setVisible(s.mode == "mute")
        self.stop_hint.setText(tr("热键 {hk}", hk=format_hotkey(s.tts_stop_hotkey)))

    # ---------- 动作 ----------
    def _enabled(self) -> None:
        if self.service is not None:
            self.service.sync()
        hotkeys = self.ctx.hotkeys
        if hotkeys is not None and hotkeys.listeners:
            hotkeys.register_all()              # 停止朗读的热键只在朗读开着时占用
        self.reload_choices()
        if self.ctx.settings.tts_enabled and self.ctx.settings.mode == "mute":
            self.ctx.flash(tr("用朗读时需要保持开麦，改用按键触发。"))

    def _use_hotkey(self) -> None:
        self.ctx.settings.mode = "ptt"
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("mode")
        self._tick()

    def _chosen(self, combo: Combo, key: str) -> None:
        setattr(self.ctx.settings, key, str(combo.currentData() or ""))
        self.ctx.schedule_save()

    def _test(self) -> None:
        if self.service is not None:
            self.service.test()

    def _stop(self) -> None:
        if self.service is not None:
            self.service.stop_speaking()

    def _on_event(self, name: str, payload: object) -> None:
        if name != "tts_test" or not isinstance(payload, dict):
            return
        if not payload.get("ok"):
            self.ctx.flash(tr("输出设备还没打开，测不了"))
        elif payload.get("loop"):
            self.ctx.flash(tr("识别麦克风听得到朗读，会自己认自己：换一个只有人声的麦克风"))
        else:
            self.ctx.flash(tr("识别麦克风听不到朗读，没有回环"))
