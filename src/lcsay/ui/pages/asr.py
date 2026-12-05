"""语音识别页：麦克风与识别参数、识别模型下载/加载、扬声器通道与它的窗口样式。
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLabel, QProgressBar, QPushButton, QWidget

from ...audio import level_ratio, list_devices, match_input_device
from ...i18n import tr
from ...pin_model import PinStyle, default_size
from ...ui_common import BACKEND_LABELS, MODE_LABELS, OVERLAY_THEME_LABELS
from .. import icons
from ..context import AppContext
from ..controllers import ensure_controllers
from ..forms import Card, FormBuilder, hbox, lang_options
from ..theme import current_tokens
from ..widgets.controls import Combo
from ..widgets.indicators import LevelBar
from . import Page, PageSpec

log = logging.getLogger("ui.asr")

#: 驱动的常用顺序：WASAPI 延迟最低，其次 DirectSound、MME，WDM-KS 兼容性最差
HOST_ORDER = ["Windows WASAPI", "Windows DirectSound", "MME", "Windows WDM-KS"]


class AsrPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self.models, self.speaker = ensure_controllers(ctx)
        self._devices: list[dict] = []
        self._host_devices: list[dict] = []
        self._build_recognition()
        self._build_model()
        self._build_speaker()
        self.body.addStretch(1)
        self.models.changed.connect(self._render_model)
        self.speaker.listening_changed.connect(self._on_listening)
        self._render_model()
        self.refresh_devices()
        self.refresh_speaker_devices()
        ctx.settings_changed.connect(self._on_setting)

    # ---------- 识别参数 ----------
    def _build_recognition(self) -> None:
        card = Card(parent=self)
        form = FormBuilder(self.ctx, card.grid, card)
        self.form = form
        # 驱动单独一栏：同一支麦克风在四套接口下各出现一次，全塞一个下拉里会重名
        self.host_combo = Combo(card)
        self.host_combo.currentIndexChanged.connect(self._on_host_change)
        form.add_row("驱动", self.host_combo)
        self.device_combo = Combo(card)
        self.device_combo.currentIndexChanged.connect(self._on_device_change)
        refresh = QPushButton(tr("刷新"), card)
        refresh.clicked.connect(self.refresh_devices)
        self.monitor_btn = QPushButton(tr("试听"), card)
        self.monitor_btn.setCheckable(True)
        self.monitor_btn.setToolTip(tr("把麦克风声音放给自己听，建议戴耳机；播放设备在「输出」页选"))
        self.monitor_btn.clicked.connect(self._toggle_monitor)
        self.meter = LevelBar(card)             # 说句话看它动不动，就知道选对没有
        form.add_row("麦克风", hbox(self.monitor_btn, self.device_combo, refresh, self.meter))
        self._monitor_timer = QTimer(self)
        self._monitor_timer.setInterval(50)
        self._monitor_timer.timeout.connect(self._show_monitor_level)
        self.device_combo.setSizePolicy(self.host_combo.sizePolicy())
        refresh.setProperty("kind", "ghost")
        self._monitor_icon()
        form.combo("mode", "触发方式", [(k, MODE_LABELS[k]) for k in ("mute", "ptt", "hold")],
                   on_change=lambda _v: self._show_mute_rows())
        start = card.grid.count()
        form.spin("osc_listen_port", "静音联动接收端口", 1, 65535, 1, width=90)
        form.hint("需要 VRChat 打开 OSC；只在本机接收。",
                  more='在本机接收 VRChat 发出的静音状态（OSC，VRChat 默认发到 9001），下一次开关麦起生效。其它触发方式下不占端口。')  # noqa: E501
        self.mute_note = form.hint("")
        self._mute_rows = form.widgets_since(start)
        if self.ctx.mute_sync is not None:
            self.ctx.mute_sync.changed.connect(self._show_mute_rows)
        self._show_mute_rows()
        self.backend_combo = form.combo(
            "asr_backend", "识别后端", [(k, BACKEND_LABELS[k]) for k in ("cpu", "vulkan")],
            on_change=self._on_backend_picked)
        self.bench_btn = QPushButton(tr("测试哪个快"), card)
        self.bench_btn.clicked.connect(lambda: self.models.start_bench())
        self.bench_label = QLabel("", card)
        self.bench_label.setProperty("role", "hint")
        self.bench_label.setWordWrap(True)
        bench_row = hbox(self.bench_btn, self.bench_label)
        bench_row.setStretch(1, 1)
        form.add_row("", bench_row)
        form.check("live_caption", "实时字幕")
        form.spin("caption_step_ms", "字幕重识别间隔 ms（0=自动）", 0, 3000, 100)
        form.spin("caption_window_s", "字幕窗口秒数", 2, 30, 1)
        form.spin("caption_min_silence_ms", "字幕定稿静音 ms", 200, 2000, 50)
        form.spin("max_speech_s", "单段上限秒", 3, 60, 1)
        self.body.addWidget(card)

    def _show_mute_rows(self) -> None:
        """静音联动的端口与状态只在选了它时露出来。"""
        on = self.ctx.settings.mode == "mute"
        note = self.ctx.mute_sync.note if self.ctx.mute_sync is not None else ""
        self.mute_note.setText(note)
        for widget in self._mute_rows:
            widget.setVisible(on and (widget is not self.mute_note or bool(note)))

    def _on_backend_picked(self, _value: object) -> None:
        self.ctx.settings.asr_backend_picked = True
        self.ctx.schedule_save()
        self.models.unload_for_backend_change()

    def _mark_recommended(self) -> None:
        best = self.ctx.settings.asr_recommended
        for index in range(self.backend_combo.count()):
            key = self.backend_combo.itemData(index)
            text = tr(BACKEND_LABELS[key])
            if key == best:
                text += tr("（推荐）")
            self.backend_combo.setItemText(index, text)
        self.bench_btn.setEnabled(not self.models.loading)
        self.bench_label.setText(self.models.bench_text)

    # ---------- 麦克风试听 ----------
    @property
    def _player(self):
        return getattr(self.ctx.engine, "player", None)

    def _toggle_monitor(self, on: bool) -> None:
        player = self._player
        if on and player is not None:
            s = self.ctx.settings
            device: int | None = s.mic_device if s.mic_device >= 0 else None
            if s.mic_device_name:
                found, ok = match_input_device(self._devices, s.mic_device,
                                               s.mic_device_name, s.mic_hostapi)
                device = found if ok else None
            player.device, player.volume = s.playback_device, s.playback_volume
            if not player.start_monitor(device):
                self.ctx.flash(tr("麦克风试听打不开，换个设备试试"))
        elif player is not None:
            player.stop_monitor()
        self._monitor_icon()

    def _monitor_icon(self) -> None:
        on = bool(self._player is not None and self._player.monitoring)
        self.monitor_btn.setChecked(on)
        self.monitor_btn.setText(tr("停止") if on else tr("试听"))
        self.monitor_btn.setIcon(icons.icon("pause" if on else "play", current_tokens().dim, 14))
        if on:
            self._monitor_timer.start()
        else:
            self._monitor_timer.stop()
            self.meter.set_level(None)

    def _show_monitor_level(self) -> None:
        player = self._player
        if player is not None:
            self.meter.set_level(level_ratio(player.monitor_rms))

    def _restart_monitor(self) -> None:
        """换了麦克风或播放设备：正在试听就按新的重开。"""
        if self._player is not None and self._player.monitoring:
            self._toggle_monitor(True)

    def hideEvent(self, event) -> None:
        if self._player is not None and self._player.monitoring:
            self._toggle_monitor(False)
        super().hideEvent(event)

    def _on_setting(self, key: str) -> None:
        if key == "playback_device":
            self._restart_monitor()

    def refresh_devices(self) -> None:
        """刷新驱动列表与麦克风列表（麦克风按当前驱动过滤）。"""
        try:
            devices = list_devices()
        except Exception as exc:                # noqa: BLE001
            log.info("列出麦克风失败：%s", exc)
            devices = []
        self._devices = devices
        hosts: list[str] = []
        for device in devices:
            if device["hostapi"] not in hosts:
                hosts.append(device["hostapi"])
        hosts.sort(key=lambda h: HOST_ORDER.index(h) if h in HOST_ORDER else len(HOST_ORDER))
        s = self.ctx.settings
        want = (s.mic_hostapi or "").strip()
        if want not in hosts:
            current = next((d for d in devices if d["index"] == s.mic_device), None)
            want = current["hostapi"] if current else (hosts[0] if hosts else "")
        self.host_combo.blockSignals(True)
        self.host_combo.clear()
        self.host_combo.addItems(hosts)
        self.host_combo.setCurrentIndex(max(0, hosts.index(want)) if want in hosts else 0)
        self.host_combo.blockSignals(False)
        self._fill_device_list()

    def _fill_device_list(self) -> None:
        host = self.host_combo.currentText()
        self._host_devices = [d for d in self._devices if d["hostapi"] == host]
        combo = self.device_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr("系统默认"), -1)
        for device in self._host_devices:
            combo.addItem(f"{device['index']}: {device['name']}", device["index"])
        s = self.ctx.settings
        current: int | None = s.mic_device
        if s.mic_device_name:                   # 序号会挪位，以名称为准
            found, ok = match_input_device(self._host_devices, current, s.mic_device_name, host)
            current = found if ok else -1
        index = combo.findData(current) if current is not None and current >= 0 else 0
        combo.setCurrentIndex(max(0, index))
        combo.blockSignals(False)

    def _on_host_change(self, _index: int) -> None:
        self.ctx.settings.mic_hostapi = self.host_combo.currentText()
        self._fill_device_list()
        self._on_device_change(self.device_combo.currentIndex())

    def _on_device_change(self, index: int) -> None:
        s = self.ctx.settings
        if index <= 0 or index - 1 >= len(self._host_devices):
            s.mic_device, s.mic_device_name = -1, ""
        else:
            device = self._host_devices[index - 1]
            s.mic_device, s.mic_device_name = device["index"], device["name"]
            s.mic_hostapi = device["hostapi"]
        self.ctx.schedule_save()
        self._restart_monitor()

    # ---------- 识别模型 ----------
    def _build_model(self) -> None:
        card = Card("语音识别模型",
                    "首次使用要下载识别模型（约 811 MiB，可断点续传）。", more='首次使用需要下载 Qwen3-ASR 模型（约 811 MiB，可断点续传）。下载源可在下面切换；模型只影响识别，不影响翻译。识别后端选 vulkan 时，同一个按钮还会下载约 17 MB 的显卡加速库（依次尝试清华、阿里、腾讯、中科大镜像，最后才是官方源）。', parent=self)  # noqa: E501
        self.model_card = card
        form = FormBuilder(self.ctx, card.grid, card)
        self.model_label = QLabel("…", card)
        form.add_row("状态", self.model_label)
        self.mirror_combo = Combo(card)
        for name, label in self.models.mirrors():
            self.mirror_combo.addItem(tr(label), name)
        form.add_row("下载源", self.mirror_combo, stretch=False)
        self.download_btn = QPushButton(tr("下载模型"), card)
        self.download_btn.clicked.connect(
            lambda: self.models.start_download(self.mirror_combo.currentData()))
        self.cancel_btn = QPushButton(tr("中断"), card)
        self.cancel_btn.clicked.connect(self.models.cancel_download)
        self.load_btn = QPushButton(tr("加载模型"), card)
        self.load_btn.clicked.connect(lambda: self.models.start_load())
        row_holder = QWidget(card)
        row_holder.setLayout(hbox(self.download_btn, self.cancel_btn, self.load_btn, -1))
        form.add_full(row_holder)
        self.progress = QProgressBar(card)
        self.progress.setRange(0, 100)
        self.progress.setFixedHeight(6)
        form.add_full(self.progress)
        self.model_hint = QLabel("", card)
        self.model_hint.setProperty("role", "hint")
        self.model_hint.setWordWrap(True)
        form.add_full(self.model_hint)
        self.body.addWidget(card)

    def _render_model(self) -> None:
        v = self.models.view
        self._mark_recommended()
        self.model_label.setText(tr(v.label))
        self.model_hint.setText(tr(v.hint) if v.hint else "")
        if v.busy:
            self.progress.setRange(0, 0)        # 不确定态：Qt 自己来回跑
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(round(v.percent))
        self.download_btn.setEnabled(v.can_download)
        self.cancel_btn.setEnabled(v.can_cancel)
        self.load_btn.setText(tr(v.load_text))
        self.load_btn.setEnabled(v.can_load)

    # ---------- 扬声器通道 ----------
    def _build_speaker(self) -> None:
        card = Card("扬声器通道",
                    "识别电脑正在播放的声音，只显示在固定窗口里，不进 VRChat 气泡。", more='采集电脑正在播放的声音（游戏对白、别人在语音里说的话），识别结果只显示在屏幕左上角那个固定窗口里，不进 VRChat 气泡。它跟着系统默认播放设备走，不需要装虚拟声卡。这条通道和麦克风走**同一套**实时字幕配置（重识别间隔、单句窗口、定稿静音三处设置共用），窗口只显示已经确定的部分，一句定稿就送进翻译，同时继续听下一句；关掉识别页的「实时字幕」会退回整段识别。',  # noqa: E501
                    parent=self)
        self.speaker_card = card
        form = FormBuilder(self.ctx, card.grid, card)
        self.speaker_form = form
        self.speaker_switch = form.check("speaker_enabled", "启用扬声器识别",
                                         on_change=lambda on: self.speaker.set_enabled(bool(on)))
        self.speaker_device_combo = Combo(card)
        self.speaker_device_combo.currentIndexChanged.connect(self._on_speaker_device_change)
        refresh = QPushButton(tr("刷新"), card)
        refresh.setProperty("kind", "ghost")
        refresh.clicked.connect(self.refresh_speaker_devices)
        self.speaker_device_label = QLabel("", card)
        self.speaker_device_label.setProperty("role", "hint")
        self.speaker_device_label.setWordWrap(True)
        self.speaker_device_label.setMinimumWidth(120)
        device_row = hbox(self.speaker_device_combo, refresh, self.speaker_device_label)
        device_row.setStretch(2, 1)
        form.add_row("采集设备", device_row)
        source = form.combo("speaker_source_lang", None, lang_options(True), translate=False,
                            width=150)
        target = form.combo("speaker_target_lang", None, lang_options(False), translate=False,
                            width=150)
        form.add_row("源语言 → 目标语言", hbox(source, QLabel("→"), target, -1))
        form.check("speaker_pinyin_enabled", "窗口里的中文译文带拼音")
        form.spin("speaker_vad_silence_ms", "句界静音 ms", 200, 2000, 50)
        form.check("speaker_pin", "显示窗口（可拖到任意位置，下次打开回到原位）",
                   on_change=lambda _on: self.ctx.settings_changed.emit("speaker_pin"))
        # 扬声器窗口的显示配置：窗口右上角齿轮改的也是这几项，两处共用同一批字段
        form.spin("speaker_pin_font_size", "窗口字号", 8, 32, 1)
        form.spin("speaker_pin_line_height", "窗口行高像素", 12, 64, 2)
        form.spin("speaker_pin_opacity", "窗口不透明度", 0.3, 1.0, 0.02)
        form.spin("speaker_pin_history_limit", "窗口历史条数（0=无限）", 0, 9999, 10)
        form.combo("speaker_pin_theme", "窗口配色",
                   [(k, OVERLAY_THEME_LABELS[k]) for k in ("auto", "dark", "light")], width=180)
        form.check("speaker_pin_show_time", "窗口里显示时间戳")
        form.check("speaker_pin_show_scrollbar", "窗口里显示滚动条")
        reset = QPushButton(tr("恢复默认样式与尺寸"), card)
        reset.setProperty("kind", "ghost")
        reset.clicked.connect(self._reset_pin_style)
        holder = QWidget(card)
        holder.setLayout(hbox(reset, -1))
        form.add_full(holder)
        form.hint("热键在「关于」页改；跟随系统默认播放设备。",
                  more='触发热键在「关于」页配置。采集走 WASAPI 回环，跟随系统默认播放设备，所以不提供驱动选择：拔耳机或换默认设备时自动换到新设备。源语言选「自动」由识别模型判断对方说的是什么语言，目标语言才是翻成什么语言（通常与麦克风相反）。')  # noqa: E501
        self.body.addWidget(card)

    def refresh_speaker_devices(self) -> None:
        """默认的 WASAPI 回环排第一（自动），其余回环与混音设备跟在后面。"""
        try:
            from ...audio_loop import (
                default_output_name,
                list_loopback_devices,
                list_mix_devices,
            )

            default_name = default_output_name()
            devices = list_loopback_devices() + list_mix_devices()
        except Exception as exc:                # noqa: BLE001
            devices, default_name = [], ""
            log.info("探测扬声器设备失败：%s", exc)
        names: list[str] = []
        for device in devices:
            if device.name not in names:
                names.append(device.name)
        combo = self.speaker_device_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr("（自动：跟随默认播放设备）"), "")
        for name in names:
            combo.addItem(name, name)
        wanted = (self.ctx.settings.speaker_device_name or "").strip()
        combo.setCurrentIndex(max(0, combo.findData(wanted)) if wanted in names else 0)
        combo.blockSignals(False)
        self.speaker_device_label.setText(
            tr("默认输出：{name}").format(name=default_name) if default_name else "")

    def _on_speaker_device_change(self, _index: int) -> None:
        s = self.ctx.settings
        s.speaker_device_name = str(self.speaker_device_combo.currentData() or "")
        s.speaker_device_index = -1
        self.ctx.schedule_save()
        self.ctx.flash(tr("扬声器设备已切换：{name}").format(
            name=s.speaker_device_name or tr("自动")))

    def _on_listening(self, on: bool) -> None:
        self.speaker_switch.blockSignals(True)
        self.speaker_switch.setChecked(bool(on))
        self.speaker_switch.blockSignals(False)

    def _reset_pin_style(self) -> None:
        """恢复默认样式，尺寸一起重置回「宽 520 × 约十行」。"""
        width, height = default_size()
        fresh = PinStyle()
        s = self.ctx.settings
        s.speaker_pin_font_size = fresh.font_size
        s.speaker_pin_line_height = fresh.line_height
        s.speaker_pin_opacity = fresh.opacity
        s.speaker_pin_show_time = fresh.show_time
        s.speaker_pin_show_scrollbar = fresh.show_scrollbar
        s.speaker_pin_theme = fresh.theme
        s.speaker_pin_history_limit = fresh.history_limit
        s.speaker_pin_width = width
        s.speaker_pin_height = height
        self.speaker_form.reload()
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("speaker_pin_width")   # 开着的窗口立刻跟着变
        self.ctx.flash(tr("扬声器窗口已恢复默认样式与尺寸"))

    def on_shown(self) -> None:
        self._render_model()

    def on_state(self, state: dict) -> None:
        if self._monitor_timer.isActive():
            return                              # 试听时由定时器喂电平
        recording = state.get("phase") == "recording"
        self.meter.set_level(state.get("level") if recording else None)
