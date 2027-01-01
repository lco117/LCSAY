"""语音识别页：麦克风、触发方式、识别模型下载/加载、实时字幕、断句。
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLabel, QProgressBar, QPushButton, QWidget

from ... import cloud_asr, providers
from ...asr import cohere_language
from ...audio import list_devices, match_input_device
from ...edge_asr import supported_language as edge_supported
from ...i18n import tr
from ...model_cleanup import asr_deletable, asr_location
from ...models import model_status
from ...sensevoice import supported_language
from ...settings import CLOUD_ASR, LANG_LABELS, ONLINE_ASR
from ...ui_common import ASR_MODEL_LABELS, BACKEND_LABELS, MODE_LABELS
from .. import icons
from ..context import AppContext
from ..controllers import ensure_controllers
from ..forms import Card, FormBuilder, hbox
from ..small_models import small_models
from ..theme import current_tokens
from ..widgets.controls import Combo
from ..widgets.indicators import GATE_MIN_DB, ThresholdBar
from ..widgets.model_files import delete_button, move_button, path_label, path_row, show_path
from ..widgets.turn_end_model import TurnEndState
from . import Page, PageSpec

log = logging.getLogger("ui.asr")

#: 驱动的常用顺序：WASAPI 延迟最低，其次 DirectSound、MME，WDM-KS 兼容性最差
HOST_ORDER = ["Windows WASAPI", "Windows DirectSound", "MME", "Windows WDM-KS"]

COHERE = "cohere-nano"          # 设置里的 asr_model
LOCAL = ("cpu", "vulkan")       # 这两种 asr_backend 下 asr_model 才算数


class AsrPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self.models, _speaker = ensure_controllers(ctx)
        self._provider: str = ctx.settings.asr_api_provider
        self._size: str = ctx.settings.asr_model    # 换了没下载成，要换回去的那个
        self._qwen_size = "" if self._size == COHERE else self._size   # 换回 Qwen 时用
        self._devices: list[dict] = []
        self._host_devices: list[dict] = []
        self._build_microphone()
        self._build_trigger()
        self._build_model()
        self._build_caption()
        self._build_partial()
        self._build_endpoint()
        self.body.addStretch(1)
        self.models.changed.connect(self._render_model)
        self._render_model()
        self._show_backend_note()
        self.refresh_devices()
        ctx.settings_changed.connect(self._on_setting)

    # ---------- 麦克风 ----------
    def _build_microphone(self) -> None:
        card = Card("麦克风", parent=self)
        form = FormBuilder(self.ctx, card.grid, card)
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
        self.monitor_btn.setToolTip(tr("把麦克风声音放给自己听，建议戴耳机；播放设备在「发送与悬浮条」页选"))
        self.monitor_btn.clicked.connect(self._toggle_monitor)
        form.add_row("麦克风", hbox(self.monitor_btn, self.device_combo, refresh))
        self.anchors["mic"] = self.device_combo
        # 音量阈值：低于它的声音不送识别（外放时挡掉喇叭声）；条就是实时输入电平，
        # 说句话看它动不动，就知道选对麦克风没有
        s = self.ctx.settings
        self.meter = ThresholdBar(card)
        self.meter.set_threshold(s.mic_gate_db)
        self.meter.threshold_changed.connect(self._on_gate_moved)
        self.gate_label = QLabel("", card)
        self.gate_label.setProperty("role", "hint")
        self.gate_label.setMinimumWidth(56)
        self._show_gate_db(s.mic_gate_db)
        form.add_row("音量阈值", hbox(self.meter, self.gate_label))
        form.hint("外放时麦克风会拾到喇叭的声音：把竖条拖到「比自己说话低、比喇叭声高」的位置，低于竖条的声音不会被识别；拖到最左边就是不过滤。",
                  more="条的长度是麦克风实时音量（试听或录音时会动）。竖条左边的部分显示成灰色，表示这个音量会被当成静音丢掉；说话时条越过竖条才会被识别。只作用于麦克风，不影响扬声器通道。")
        self._monitor_timer = QTimer(self)
        self._monitor_timer.setInterval(50)
        self._monitor_timer.timeout.connect(self._show_monitor_level)
        self.device_combo.setSizePolicy(self.host_combo.sizePolicy())
        self._monitor_icon()
        self.body.addWidget(card)

    # ---------- 触发方式 ----------
    def _build_trigger(self) -> None:
        card = Card("触发方式", parent=self)
        form = FormBuilder(self.ctx, card.grid, card)
        form.combo("mode", "触发方式", [(k, MODE_LABELS[k]) for k in ("mute", "ptt", "hold")],
                   on_change=lambda _v: self._show_mute_rows())
        start = card.grid.count()
        form.check("osc_query", "自动分配端口（OSCQuery）",
                   on_change=lambda _on: self._show_mute_rows())
        before_port = card.grid.count()
        form.spin("osc_listen_port", "静音联动接收端口", 1, 65535, 1, width=90)
        self._port_row = form.widgets_since(before_port)
        form.hint("需要 VRChat 打开 OSC；只在本机接收。",
                  more='在本机接收 VRChat 发出的静音状态，下一次开关麦起生效。其它触发方式下不占端口。')  # noqa: E501
        self.mute_note = form.hint("")
        self._mute_rows = form.widgets_since(start)
        if self.ctx.mute_sync is not None:
            self.ctx.mute_sync.changed.connect(self._show_mute_rows)
        self._show_mute_rows()
        self.body.addWidget(card)

    # ---------- 实时字幕 ----------
    def _build_caption(self) -> None:
        card = Card("实时字幕", parent=self)
        form = FormBuilder(self.ctx, card.grid, card)
        form.check("live_caption", "实时字幕")
        form.spin("caption_step_ms", "字幕重识别间隔（0=自动）", 0, 3000, 100, unit="ms")
        form.check("caption_unthrottled", "字幕不限频（高级）")
        form.spin("caption_window_s", "字幕窗口长度", 2, 30, 1, unit="秒")
        self.body.addWidget(card)

    # ---------- 话没说完就先显示 ----------
    def _build_partial(self) -> None:
        card = Card("话没说完就先显示", parent=self)
        form = FormBuilder(self.ctx, card.grid, card)
        form.check("live_chatbox", "实时上屏：话没说完先刷进 VRChat 气泡")
        form.spin("live_chatbox_gap_s", "实时上屏最短间隔", 0.3, 3.0, 0.1, unit="秒")
        form.check("partial_translate", "边说边翻：话没说完先出译文")
        self.body.addWidget(card)

    # ---------- 断句 ----------
    def _build_endpoint(self) -> None:
        card = Card("断句", parent=self)
        form = FormBuilder(self.ctx, card.grid, card)
        form.spin("caption_min_silence_ms", "字幕定稿静音", 200, 2000, 50, unit="ms")
        self.turn_switch = form.check(
            "caption_turn_end", "听语气判断说完了没有（停下来想词时不切开）",
            on_change=self._turn_end_switched)
        form.hint("停顿时先听语气判断你说完没有：像没说完就继续等，最多等到下面设的时间。不到 1 秒的短句照旧只看静音。只对本机识别生效，第一次用时自动下载一个约 8 MB 的模型。判断不总是对的，觉得变慢就把时间调短，或者关掉。")  # noqa: E501
        start = card.grid.count()
        form.spin("caption_turn_wait_s", "最多等多久", 0.5, 5.0, 0.5, unit="秒",
                  on_change=lambda _v: small_models(self.ctx).apply())
        self.turn_wait_rows = form.widgets_since(start)
        self.turn_state = TurnEndState(self.ctx, card)
        form.add_full(self.turn_state)
        self._show_turn_wait()
        form.spin("max_speech_s", "单段上限", 3, 60, 1, unit="秒")
        self.body.addWidget(card)

    def _show_turn_wait(self) -> None:
        for widget in self.turn_wait_rows:
            widget.setVisible(self.ctx.settings.caption_turn_end)

    def _turn_end_switched(self, on: bool) -> None:
        self._show_turn_wait()
        self.turn_state.switched(on)
        small_models(self.ctx).apply()

    def _show_mute_rows(self) -> None:
        """静音联动的端口与状态只在选了它时露出来。"""
        on = self.ctx.settings.mode == "mute"
        note = self.ctx.mute_sync.note if self.ctx.mute_sync is not None else ""
        self.mute_note.setText(note)
        for widget in self._mute_rows:
            widget.setVisible(on and (widget is not self.mute_note or bool(note)))

    # 下拉框里的「识别后端」把 Cohere 单列两项；设置里存的还是 asr_backend（在哪跑）
    # 加 asr_model（哪个模型）
    def _backend_key(self) -> str:
        s = self.ctx.settings
        cohere = s.asr_model == COHERE and s.asr_backend in LOCAL
        return f"cohere-{s.asr_backend}" if cohere else s.asr_backend

    def _sync_backend_combo(self) -> None:
        box = self.backend_combo
        box.blockSignals(True)
        box.setCurrentIndex(max(0, box.findData(self._backend_key())))
        box.blockSignals(False)

    def _qwen_size_to_use(self) -> str:
        """从 Cohere 换回来用哪个大小：本次用过的；没有就看下载了哪个。"""
        if self._qwen_size:
            return self._qwen_size
        backend = self.ctx.settings.asr_backend
        only_big = (model_status(backend, "1.7b")["present"]
                    and not model_status(backend, "0.6b")["present"])
        return "1.7b" if only_big else "0.6b"

    def _on_backend_picked(self, index: int) -> None:
        key = str(self.backend_combo.itemData(index))
        s = self.ctx.settings
        was_backend, was_model = s.asr_backend, s.asr_model
        s.asr_backend = key.removeprefix("cohere-")
        if key.startswith("cohere-"):
            s.asr_model = COHERE
        elif s.asr_backend in LOCAL and s.asr_model == COHERE:
            s.asr_model = self._qwen_size_to_use()
        self._size = s.asr_model
        s.asr_backend_picked = True
        self.ctx.schedule_save()
        if was_backend in LOCAL and was_model != s.asr_model:     # 换了模型，没下载过要先问
            self.models.model_changed(was_model, self.mirror_combo.currentData(), was_backend)
        else:
            self.models.unload_for_backend_change()
        self.ctx.settings_changed.emit("asr_backend")    # 各页的语言下拉跟着增减「自动」

    def _on_size_picked(self, _value: object) -> None:
        previous, self._size = self._size, self.ctx.settings.asr_model
        self._qwen_size = self._size
        self.models.model_changed(previous, self.mirror_combo.currentData())
        self._show_backend_note()

    def _show_backend_note(self) -> None:
        """选了 SenseVoice / 在线识别：说清它的取舍；源语言它不认就直说。"""
        s = self.ctx.settings
        backend = s.asr_backend
        other = backend == "sensevoice" or backend in ONLINE_ASR
        cohere = not other and s.asr_model == COHERE
        for widget in self._qwen_only:
            widget.setVisible(not other)
        for widget in self._size_rows:
            widget.setVisible(not other and not cohere)
        for widget in self._cohere_rows:
            widget.setVisible(cohere)
        for widget in self._sv_only:
            widget.setVisible(backend == "sensevoice")
        for widget in self._online_only:
            widget.setVisible(backend in ONLINE_ASR)
        for widget in self._api_only:
            widget.setVisible(backend == "api")
        for widget in self._ali_only:
            widget.setVisible(backend in ("aliqwen", "alifun"))
        for widget in self._fun_only:
            widget.setVisible(backend == "alifun")
        self._show_bench()
        if not other and not cohere:
            self.backend_note.setVisible(False)
            return
        codes = [s.source_lang] + ([s.speaker_source_lang] if s.speaker_enabled else [])
        if cohere:
            text = tr("Cohere 2 Nano 只认 14 种语言：中文、英语、日语、韩语、越南语、阿拉伯语、法语、德语、意大利语、西班牙语、葡萄牙语、荷兰语、波兰语、希腊语。不支持热词。源语言选定一种比选「自动」更准。")  # noqa: E501
            bad = [c for c in dict.fromkeys(codes) if c != "auto" and cohere_language(c) is None]
            if bad:
                text += " " + tr("当前源语言（{langs}）不在其中，会识别不准，建议换回 Qwen3-ASR。", langs=" / ".join(tr(LANG_LABELS.get(c, c)) for c in bad))  # noqa: E501
        elif backend == "edge":
            text = tr("Edge 在线识别把声音发到微软的服务器识别，本机几乎不占 CPU 和显卡，适合低配电脑。它借用的是 Edge 浏览器的内部接口，不是正式开放的服务，微软一改就可能突然用不了；需要连得上微软（连不上可以打开下面的代理开关），不支持热词。字幕关着时也是边说边识别，只是不显示。")  # noqa: E501
            bad = [c for c in dict.fromkeys(codes) if not edge_supported(c)]
            if "auto" in bad:
                text += " " + tr("Edge 在线识别不能自动判断语言：语言下拉里不提供「自动」，原先选了自动的按中文识别。")  # noqa: E501
            names = " / ".join(tr(LANG_LABELS.get(c, c)) for c in bad if c != "auto")
            if names:
                text += " " + tr("当前源语言（{langs}）Edge 在线识别不支持，建议换回 Qwen3-ASR。", langs=names)  # noqa: E501
        elif backend in CLOUD_ASR:
            bad = []                            # 语言不在表里也能用，只是不能明说
            if backend == "api":
                text = tr("每说完一句，就把这句的声音发给所选的服务商；说话途中不出字，「边说边翻」也用不了。开着扬声器通道时，别人的声音也会发过去。费用由服务商收，不支持热词。")  # noqa: E501
            else:
                text = tr("说话时声音实时发给阿里云，边说边出字；没人说话时不发。开着扬声器通道时，别人的声音也会发过去。费用由阿里云按时长收。")  # noqa: E501
            unknown = [c for c in dict.fromkeys(codes)
                       if c != "auto" and not cloud_asr.supported_language(backend, c)]
            if unknown:
                text += " " + tr("当前源语言（{langs}）不在它的语言表里，由它自己判断，可能不准。",
                                 langs=" / ".join(tr(LANG_LABELS.get(c, c)) for c in unknown))
        else:
            text = tr("SenseVoice 只用 CPU、不占显卡；只认中文、英语、日语、韩语、粤语，不支持热词。")  # noqa: E501
            bad = [c for c in dict.fromkeys(codes) if not supported_language(c)]
            names = " / ".join(tr(LANG_LABELS.get(c, c)) for c in bad)
            if bad:
                text += " " + tr("当前源语言（{langs}）不在其中，会识别不准，建议换回 Qwen3-ASR。", langs=names)  # noqa: E501
        self.backend_note.setProperty("role", "danger" if bad else "hint")
        style = self.backend_note.style()
        style.unpolish(self.backend_note)
        style.polish(self.backend_note)
        self.backend_note.setText(text)
        self.backend_note.setVisible(True)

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
        self._show_bench()

    def _show_bench(self) -> None:
        """没测过时那一行不占位置。"""
        qwen = self.ctx.settings.asr_backend not in ("sensevoice", *ONLINE_ASR)
        self.bench_label.setVisible(qwen and bool(self.bench_label.text()))

    # ---------- 音量阈值 ----------
    def _show_gate_db(self, db: int) -> None:
        self.gate_label.setText(f"{int(db)} dB" if db > GATE_MIN_DB else tr("不过滤"))

    def _on_gate_moved(self, db: int) -> None:
        self.ctx.settings.mic_gate_db = int(db)
        self._show_gate_db(db)
        self.ctx.schedule_save()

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
            self.meter.clear_level()

    def _show_monitor_level(self) -> None:
        player = self._player
        if player is not None:
            self.meter.set_rms(player.monitor_rms)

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
        elif key == "asr_model":
            self._size = self.ctx.settings.asr_model
            if self._size != COHERE:
                self._qwen_size = self._size
            self._sync_backend_combo()
            self._show_backend_note()
        elif key in ("asr_backend", "source_lang", "speaker_source_lang", "speaker_enabled"):
            self._sync_backend_combo()
            self._show_backend_note()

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
                    "首次使用要下载识别模型（可断点续传）。", more='首次使用需要下载 Qwen3-ASR 模型（约 811 MiB，可断点续传）。下载源可在下面切换；模型只影响识别，不影响翻译。识别后端选 vulkan 时，同一个按钮还会下载约 17 MB 的显卡加速库（依次尝试清华、阿里、腾讯、中科大镜像，最后才是官方源）。', parent=self)  # noqa: E501
        self.model_card = card
        form = FormBuilder(self.ctx, card.grid, card)
        self.backend_combo = Combo(card)
        for key in ("cpu", "vulkan", "cohere-cpu", "cohere-vulkan", "sensevoice", *ONLINE_ASR):
            self.backend_combo.addItem(tr(BACKEND_LABELS[key]), key)
        self._sync_backend_combo()
        self.backend_combo.currentIndexChanged.connect(self._on_backend_picked)
        form.widgets["asr_backend"] = self.backend_combo
        form._loaders.append(self._sync_backend_combo)
        self.bench_btn = QPushButton(tr("测试哪个快"), card)
        self.bench_btn.clicked.connect(lambda: self.models.start_bench())
        backend_row = hbox(self.backend_combo, self.bench_btn)
        backend_row.setStretch(0, 1)
        form.add_row("识别后端", backend_row)
        self.anchors["model"] = self.backend_combo
        self.bench_label = QLabel("", card)
        self.bench_label.setProperty("role", "hint")
        self.bench_label.setWordWrap(True)
        form.add_full(self.bench_label)          # 隐藏时整行不占位置
        self.backend_note = form.hint("")
        self.backend_note.setWordWrap(True)
        start = card.grid.count()
        form.check("asr_proxy_enabled", "识别走本机代理端口")
        form.hint("端口在「通用与关于」页改。")
        self._online_only = form.widgets_since(start)
        self._build_cloud(form)
        start = card.grid.count()
        form.spin("sensevoice_threads", "SenseVoice 线程数", 1, 4, 1, width=90)
        form.hint("默认 2；调到 4 识别更快，但更抢游戏的 CPU。改完点「重新加载」生效。")
        self._sv_only = form.widgets_since(start)
        # 测速和下载源都只对 Qwen3-ASR 有意义：选了 SenseVoice 就收起来
        self._qwen_only: list[QWidget] = [self.bench_btn]
        start = card.grid.count()
        self.size_combo = form.combo(
            "asr_model", "识别模型", list(ASR_MODEL_LABELS.items()), on_change=self._on_size_picked)
        form.hint("1.7B 认得更准，但占显存更多（约 1.7 GB，0.6B 约 1.1 GB），出字也慢一些。显存紧张或用 CPU 识别时，建议用 0.6B。",  # noqa: E501
                  more="按模型发布方公布的成绩，1.7B 识别日语、俄语、德语明显更准，英语、韩语也更准，中文差别不大。在一张 6 GB 显存的显卡上实测，1.7B 每次识别慢两成左右；用 CPU 时慢五到七成。几个人同时说话、环境很吵时，换大模型不一定有改善。两个模型可以都留在硬盘上，随时切换。")  # noqa: E501
        self._size_rows = form.widgets_since(start)
        cohere_start = card.grid.count()
        form.hint("Cohere 2 Nano 识别一句的时间不到 0.6B 的一半，显存也少用一半，只用 CPU 时差别更大。日语、韩语、英语更准，中文不如 0.6B。")  # noqa: E501
        self._cohere_rows = form.widgets_since(cohere_start)
        self.model_label = QLabel("…", card)
        form.add_row("状态", self.model_label)
        self.mirror_combo: Combo = Combo(card)
        for name, label in self.models.mirrors():
            self.mirror_combo.addItem(tr(label), name)
        start = card.grid.count()
        form.add_row("下载源", self.mirror_combo, stretch=False)
        self._qwen_only += form.widgets_since(start)
        self.download_btn = QPushButton(tr("下载模型"), card)
        self.download_btn.clicked.connect(
            lambda: self.models.start_download(self.mirror_combo.currentData()))
        self.cancel_btn = QPushButton(tr("中断"), card)
        self.cancel_btn.clicked.connect(self.models.cancel_download)
        self.load_btn = QPushButton(tr("加载模型"), card)
        self.load_btn.clicked.connect(lambda: self.models.start_load())
        self.unload_btn = QPushButton(tr("卸载"), card)
        self.unload_btn.setToolTip(tr("从内存里卸掉，模型文件还在"))
        self.unload_btn.clicked.connect(lambda: self.models.unload())
        self.delete_btn = delete_button(self.ctx, card, self.models.delete_model,
                                        self.models.refresh)
        self.move_btn = move_button(
            self.ctx, card,
            lambda: "sensevoice" if self.ctx.settings.asr_backend == "sensevoice" else "asr",
            lambda: self.models.unload(), self.models.refresh,
            busy=lambda: self.models.loading or self.models.view.can_cancel,
            model=lambda: self.ctx.settings.asr_model)
        row_holder = QWidget(card)
        row_holder.setLayout(hbox(self.download_btn, self.cancel_btn, self.load_btn,
                                  self.unload_btn, self.delete_btn, -1))
        form.add_full(row_holder)
        self.progress = QProgressBar(card)
        self.progress.setRange(0, 100)
        self.progress.setFixedHeight(6)
        form.add_full(self.progress)
        self.model_hint = QLabel("", card)
        self.model_hint.setProperty("role", "hint")
        self.model_hint.setWordWrap(True)
        form.add_full(self.model_hint)
        self.path_label = path_label(card)
        form.add_full(path_row(card, self.path_label, self.move_btn))
        start = card.grid.count()
        form.combo("asr_idle_unload_min", "闲置时省内存",
                   [(0, "模型一直留着"), (10, "10 分钟不用就卸载"), (30, "30 分钟不用就卸载"),
                    (60, "1 小时不用就卸载")], width=220)
        form.hint("卸掉后能腾出约 0.3～1.4 GB 内存（显卡加速还有显存）。下次说话要先等一两秒重新加载，开头几个字可能漏掉。")  # noqa: E501
        self._idle_rows = form.widgets_since(start)     # 在线识别没有模型可卸
        self.body.addWidget(card)

    def _build_cloud(self, form: FormBuilder) -> None:
        """自备密钥的云端识别：哪一种用得到哪几行。"""
        start = form.grid.count()
        form.combo("asr_api_provider", "服务商", [(p.id, p.label) for p in providers.SPEECH],
                   on_change=self._on_provider_picked)
        form.entry("asr_api_url", "接口地址 base_url")
        form.entry("asr_api_model", "模型名")
        form.entry("asr_api_key", "API Key", password=True)
        self._api_only = form.widgets_since(start)
        start = form.grid.count()
        form.combo("ali_asr_region", "阿里云区域", [("cn", "北京"), ("intl", "新加坡")])
        form.entry("ali_asr_key", "阿里云百炼 API Key", password=True)
        form.hint("密钥和区域是绑定的：在哪个区域建的，这里就选哪个。")
        self._ali_only = form.widgets_since(start)
        start = form.grid.count()
        form.combo("ali_fun_model", "识别模型",
                   [("fun-asr-realtime", "Fun-ASR"),
                    ("qwen-audio-3.1-asr-flash-streaming", "Qwen-Audio 3.1（支持热词）")])
        self._fun_only = form.widgets_since(start)
        self.cloud_form = form

    def _on_provider_picked(self, value: object) -> None:
        """换一家：原来那家填的先记住，新的这家填过就还原。"""
        s = self.ctx.settings
        providers.remember(s, "speech", self._provider)
        providers.recall(s, "speech", str(value))
        self._provider = s.asr_api_provider
        self.cloud_form.reload()
        self.ctx.schedule_save()

    def _render_model(self) -> None:
        v = self.models.view
        self._sync_backend_combo()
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
        backend, size = self.ctx.settings.asr_backend, self.ctx.settings.asr_model
        online = backend in ONLINE_ASR
        self.delete_btn.setVisible(not online)
        self.move_btn.setVisible(not online)
        engine = self.ctx.engine
        self.unload_btn.setVisible(not online)
        self.unload_btn.setEnabled(engine is not None and engine.asr is not None
                                   and not self.models.loading)
        self.delete_btn.setEnabled(not v.can_cancel and not self.models.loading
                                   and asr_deletable(backend, size))
        self.size_combo.setEnabled(not self.models.loading and not v.can_cancel)
        show_path(self.path_label, "" if online else asr_location(backend, size),
                  "" if online else "sensevoice" if backend == "sensevoice" else "asr")
        self.path_label.setVisible(not online)
        for widget in self._idle_rows:
            widget.setVisible(not online)

    def on_shown(self) -> None:
        self._render_model()
        self._show_backend_note()

    def on_state(self, state: dict) -> None:
        if self._monitor_timer.isActive():
            return                              # 试听时由定时器喂电平
        recording = state.get("phase") == "recording"
        self.meter.set_rms(float(state.get("rms") or 0.0) if recording else None)
