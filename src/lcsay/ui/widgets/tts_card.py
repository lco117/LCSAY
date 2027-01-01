"""「同声传译」页的四张卡片：开关与状态、朗读声音、谁能听到、高级选项。"""

from __future__ import annotations

import os
import threading
import webbrowser

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from ... import tts_ali, tts_online, tts_route, tts_voices
from ...hotkey import format_hotkey
from ...i18n import tr
from ...tts_route import CABLE_IN
from ..context import AppContext
from ..dialogs.tts_guide import show_tts_guide
from ..forms import Card, FormBuilder, hbox, lang_options
from ..mic_watch import mic_text
from .cable_button import CableInstallButton, cable_credit
from .controls import Combo, HelpDot, ToggleSwitch
from .fish_favorites import FishFavorites
from .small_voices import SmallVoiceRows

ENGINES = (("windows", "Windows 自带语音（本机）"), ("edge", "Edge TTS（联网，非官方）"),
           ("fish", "Fish Audio（联网，自备 Key）"),
           ("deepseek", "DeepSeek（联网，自备 Key）"),
           ("ali", "阿里云百炼（联网，自备 Key）"),
           ("local", "本机小模型（中文、日语）"))
SERVICE_NAMES = {"edge": "Microsoft", "fish": "Fish Audio", "deepseek": "DeepSeek",
                 "ali": "阿里云"}
ALI_MODEL_LABELS = ((tts_ali.FLASH, "Qwen-Audio 3.1 Flash（开口快）"),
                    (tts_ali.PLUS, "Qwen-Audio 3.1 Plus（音质更好）"))
FISH_HOME_URL = "https://fish.audio/"
FISH_VOICES_URL = "https://fish.audio/app/voice-library/"
HOTKEYS_TIP = "停止朗读 {stop} · 开关同声传译 {toggle}"
FISH_MODEL_LABELS = (("s2.1-pro-free", "s2.1-pro-free（免费，有限额）"),
                     ("s3-pro-free", "s3-pro-free（免费，开口慢，常要等 7～10 秒）"),
                     ("s3-pro", "s3-pro（付费）"))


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
    """本卡是开关与状态；`voice_card`、`listen_card`、`advanced` 由页面依次摆在下面。"""

    #: 后台取到了 Edge 声音列表
    edge_listed = Signal()

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__("同声传译", "把你说话的译文读出来，让对方听到。", parent=parent)
        self.ctx = ctx
        form = self.form = FormBuilder(ctx, self.grid, self)
        self.switch = form.check("tts_enabled", "启用同声传译",
                                 on_change=lambda _on: self._enabled())
        self.guide_btn = QPushButton(tr("开启步骤"), self)
        self.guide_btn.clicked.connect(self._open_guide)
        self.grid.removeWidget(self.switch)
        form.row -= 1
        #: 两个热键收在开关旁边的「?」里
        self.hotkey_help = HelpDot(HOTKEYS_TIP, self, stop="", toggle="")
        self.switch_row = _row(self, self.switch, self.hotkey_help, 12, self.guide_btn, -1)
        form.add_full(self.switch_row)
        #: 真麦克风经不经过本软件；经过的话，同传关着时还送不送
        self._outputs: list[str] = []
        self.raw_voice = Combo(self)
        self.raw_voice.addItem("", True)
        self.raw_voice.addItem("", False)
        self.raw_voice.currentIndexChanged.connect(lambda _i: self._raw_chosen())
        form.add_row("我的麦克风原声", self.raw_voice)
        self.raw_always = ToggleSwitch(tr("同声传译关着时也送"), self)
        self.raw_always.clicked.connect(lambda _on: self._raw_chosen())
        form.add_full(self.raw_always)
        self.state = _hint(self)                 # 一直显示：现在到底在往哪儿送什么
        form.add_full(self.state)
        self._show_raw()
        volume = form.slider("tts_volume", "朗读音量", 0.05, 1.0, 0.05,
                             lambda v: f"{round(v * 100)}%", width=200)
        volume.hover_wheel = True
        volume.valueChanged.connect(lambda _v: self._volume_moved())

        self.vrc_mic = _hint(self)               # VRChat 那边选的麦克风对不对
        self.vrc_mic.hide()
        form.add_full(self.vrc_mic)
        if ctx.mic_watch is not None:
            ctx.mic_watch.changed.connect(self._show_vrc_mic)
        self.cable_btn = CableInstallButton(ctx.flash, self)
        self.cable_row = QWidget(self)
        column = QVBoxLayout(self.cable_row)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(_row(self.cable_row, self.cable_btn, -1))
        column.addWidget(cable_credit(self.cable_row))
        form.add_full(self.cable_row)
        self.trigger_btn = QPushButton(tr("改用按键触发"), self)
        self.trigger_btn.clicked.connect(self._use_hotkey)
        self.trigger_row = _row(
            self, _hint(self, tr("朗读时需要保持开麦，请改用按键触发。")), self.trigger_btn, -1)
        form.add_full(self.trigger_row)
        self.test_btn = QPushButton(tr("测试"), self)
        self.test_btn.clicked.connect(self._test)
        self.stop_btn = QPushButton(tr("停止朗读"), self)
        self.stop_btn.clicked.connect(self._stop)
        form.add_full(_row(self, self.test_btn, self.stop_btn, -1))
        ctx.settings_changed.connect(self._show_raw)
        ctx.scene_applied.connect(self._scene_applied)

        voices = self.voice_card = Card("朗读声音", parent=parent)
        form = self.voice_form = FormBuilder(ctx, voices.grid, voices)
        form.combo("tts_target_lang", "朗读语言",
                   [("", tr("和气泡一样")), *lang_options(False)], translate=False, search=True,
                   on_change=lambda _v: self._engine_chosen())
        form.check("tts_learning_mode", "学习模式")
        form.combo("tts_engine", "语音引擎", list(ENGINES),
                   on_change=lambda _v: self._engine_chosen())
        self.online_note = _hint(voices)
        form.add_full(self.online_note)
        start = voices.grid.count()
        form.check("tts_proxy_enabled", "朗读走本机代理端口",
                   on_change=lambda _on: self.reload_choices())
        form.add_full(_hint(voices, tr("端口在「通用与关于」页改。")))
        self.online_widgets = form.widgets_since(start)

        start = voices.grid.count()
        key = form.entry("fish_api_key", "Fish API Key", password=True)
        key.setPlaceholderText(tr("留空则读环境变量 FISHAUDIO_API_KEY"))
        ref = form.entry("tts_fish_ref", None)
        ref.setPlaceholderText(tts_online.FISH_REF_DEFAULT)
        self.favorites = FishFavorites(ctx, voices)
        clear = QPushButton(tr("清空"), voices)     # VR 键盘删不干净，给个一键清掉
        clear.clicked.connect(lambda _c=False: ref.clear())
        form.add_row("声线 ID（reference_id）",
                     _row(voices, ref, clear, self.favorites.button))
        form.add_full(_hint(voices, tr("留空用默认声线；在 fish.audio 挑好声音，把链接或 ID 贴进来。")))  # noqa: E501
        site = QPushButton(tr("打开 fish.audio"), voices)
        site.clicked.connect(lambda _c=False: webbrowser.open(FISH_HOME_URL))
        find = QPushButton(tr("搜索音色"), voices)
        find.clicked.connect(lambda _c=False: webbrowser.open(FISH_VOICES_URL))
        form.add_full(_row(voices, site, find, -1))
        self.fish_widgets = form.widgets_since(start)

        start = voices.grid.count()
        key = form.entry("deepseek_tts_key", "DeepSeek API Key", password=True)
        key.setPlaceholderText(tr("留空则用「翻译服务」页填的 DeepSeek Key"))
        form.combo("tts_deepseek_voice", "声音", list(tts_online.DEEPSEEK_VOICES))
        form.hint("会说中文、粤语、英语、日语、韩语等 10 种语言，别的语言用系统语音。不能调语速。")
        self.deepseek_widgets = form.widgets_since(start)

        start = voices.grid.count()
        form.combo("tts_ali_model", "模型", list(ALI_MODEL_LABELS))
        form.combo("tts_ali_voice", "声音", list(tts_ali.VOICES))
        form.combo("ali_tts_region", "阿里云区域", [("cn", "北京"), ("intl", "新加坡")])
        key = form.entry("ali_tts_key", "阿里云百炼 API Key", password=True)
        key.setPlaceholderText(tr("留空则用「语音识别」页填的 Key"))
        form.hint("Key 留空时区域也跟着「语音识别」页；那边也没填就读环境变量 DASHSCOPE_API_KEY。按量收费。Plus 只读中文和英语，别的语言自动换 Flash 读。")  # noqa: E501
        self.ali_widgets = form.widgets_since(start)
        self.small = SmallVoiceRows(ctx, form, voices)

        start = voices.grid.count()
        self.voice = Combo(voices)
        self.voice.currentIndexChanged.connect(lambda _i: self._chosen(self.voice, "tts_voice"))
        form.add_row("声音", self.voice)
        self.voice_help = _hint(voices)
        form.add_full(self.voice_help)
        self.voice_settings_btn = QPushButton(tr("添加语音…"), voices)
        self.voice_settings_btn.clicked.connect(self._open_voice_settings)
        form.add_full(_row(voices, self.voice_settings_btn, -1))
        self.local_widgets = form.widgets_since(start)
        start = voices.grid.count()
        self.edge_voice = Combo(voices)
        self.edge_voice.currentIndexChanged.connect(
            lambda _i: self._chosen(self.edge_voice, "tts_edge_voice"))
        form.add_row("Edge 声音", self.edge_voice)
        self.edge_widgets = form.widgets_since(start)

        listen = self.listen_card = Card("谁能听到朗读", parent=parent)
        form = self.listen_form = FormBuilder(ctx, listen.grid, listen)
        form.check("tts_to_others", "对方能听到朗读", on_change=lambda _on: self._tick())
        form.add_full(_hint(listen, tr("关掉后对方听不到朗读，听到的还是你的原声。")))
        form.check("tts_monitor", "我自己也能听到朗读", on_change=lambda _on: self._tick())
        self.listening = _hint(listen)           # 现在到底放到了哪个设备上
        form.add_full(self.listening)
        form.check("tts_echo_suppress", "朗读时，对方听不到我的原声（消除回音）")

        self._build_advanced(parent)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        ctx.bridge.engine_event.connect(self._on_event)
        self.edge_listed.connect(self._fill_edge)
        self._listing = False
        self.reload_choices()

    def _build_advanced(self, parent: QWidget | None) -> None:
        card = self.advanced = Card("高级选项", parent=parent)
        form = self.advanced_form = FormBuilder(self.ctx, card.grid, card)
        self.output = Combo(card)
        self.output.currentIndexChanged.connect(lambda _i: self._chosen(self.output, "tts_output"))
        form.add_row("朗读输出到", self.output)
        start = card.grid.count()
        form.slider("tts_rate", "语速", 0.5, 2.0, 0.1, lambda v: f"{v:.1f}×")
        self.rate_widgets = form.widgets_since(start)
        start = card.grid.count()
        form.combo("tts_fish_model", "Fish 模型", list(FISH_MODEL_LABELS))
        self.model_widgets = form.widgets_since(start)

    # ---------- 显示 ----------
    @property
    def service(self):
        return getattr(self.ctx.engine, "tts", None)

    def _engine_chosen(self) -> None:
        self.reload_choices()
        self.small.chosen()

    def reload_choices(self) -> None:
        """下拉框重填（进页面时：语音和设备可能变过）。"""
        s = self.ctx.settings
        target = (s.speech_lang or "").split("-")[0].lower()
        installed = tts_voices.list_voices()
        voices = [v for v in installed
                  if v.lang.lower().startswith("zh" if target == "yue" else target)]
        self._fill(self.voice, tr("自动（按目标语言）"),
                   [(v.id, f"{v.name} ({v.lang})") for v in voices], s.tts_voice)
        # 一切正常时不说话，缺语音才提示
        if not installed:
            self.voice_help.setText(
                tr("没有检测到 Windows 语音包。请点下面的「添加语音…」安装后再回来。"))
        else:
            self.voice_help.setText("" if voices else tr("电脑里没有这种语言的语音，请先添加。"))
        names = [d["name"] for d in tts_route.wasapi_devices("output")]
        self._outputs = list(names)
        if s.tts_output and s.tts_output not in names:
            names.append(s.tts_output)
        self._fill(self.output, tr("自动（VB-CABLE）"), [(n, n) for n in names], s.tts_output)
        self._show_raw()
        if s.tts_engine == "edge":
            self._fill_edge()
            self._list_edge()                   # 选了 Edge 才联网取声音列表
        self._show_parts()

    def _scene_applied(self) -> None:
        if self.isVisible():                    # 没开着的页面下次打开时会自己重填
            self.reload_choices()

    def _fill_edge(self) -> None:
        s = self.ctx.settings
        code = (s.speech_lang or "").split("-")[0].lower()
        family = "zh" if code == "yue" else code
        names = [v.id for v in tts_online._edge_cache if v.lang.lower().split("-")[0] == family]
        if s.tts_edge_voice and s.tts_edge_voice not in names:
            names.append(s.tts_edge_voice)
        self._fill(self.edge_voice, tr("自动（按目标语言）"), [(n, n) for n in names],
                   s.tts_edge_voice)

    def _list_edge(self) -> None:
        """声音列表要联网取：放后台，取到了再填。"""
        if self._listing or tts_online._edge_cache:
            return
        self._listing = True
        proxy = self.ctx.settings.tts_proxy

        def work() -> None:
            found = tts_online.edge_voices(proxy)
            self._listing = False
            if found:
                self.edge_listed.emit()

        threading.Thread(target=work, name="edge-voices", daemon=True).start()

    def _fill(self, combo: Combo, first: str, items: list[tuple[str, str]], wanted: str) -> None:
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(first, "")
        for value, label in items:
            combo.addItem(label, value)
        combo.setCurrentIndex(max(0, combo.findData(wanted)))
        combo.blockSignals(False)

    def _show_parts(self) -> None:
        engine = self.ctx.settings.tts_engine
        for widgets, shown in ((self.local_widgets, engine == "windows"),
                               (self.edge_widgets, engine == "edge"),
                               (self.fish_widgets, engine == "fish"),
                               (self.model_widgets, engine == "fish"),
                               (self.deepseek_widgets, engine == "deepseek"),
                               (self.ali_widgets, engine == "ali"),
                               (self.rate_widgets, engine != "deepseek"),
                               (self.online_widgets, engine in SERVICE_NAMES)):
            for widget in widgets:
                widget.setVisible(shown)
        self.voice_help.setVisible(engine == "windows" and bool(self.voice_help.text()))
        self.small.refresh()
        self.online_note.setVisible(engine in SERVICE_NAMES)
        self.online_note.setText(tr("译文会发给 {name}。失败时改用系统语音。",
                                    name=tr(SERVICE_NAMES.get(engine, ""))))
        self._tick()                            # 按状态出现的那几行再收一遍

    def _tick(self) -> None:
        self._show_raw()
        s = self.ctx.settings
        on = bool(s.tts_enabled)
        mic_only = not on and bool(s.mic_passthrough_always)
        self.test_btn.setEnabled(on)
        self.stop_btn.setEnabled(on)
        self.hotkey_help.set_values(stop=format_hotkey(s.tts_stop_hotkey),
                                    toggle=format_hotkey(s.tts_toggle_hotkey))
        self.trigger_row.setVisible(on and s.mode == "mute" and s.tts_to_others)
        self.listening.setText(self._listening_text())
        if not (on or mic_only):
            out = self._output_name()
            self.state.setText(
                tr("现在没有往 {out} 送声音。开启同声传译后，原声和朗读一起送过去。", out=out)
                if s.tts_passthrough
                else tr("现在没有往 {out} 送声音。开启同声传译后只送朗读，不送原声。", out=out))
            self._show_vrc_mic()
            self.cable_row.setVisible(False)
            return
        service = self.service
        state, detail = service.status if service is not None else ("off", "")
        if state == "ok" and not detail and s.mic_passthrough_always:
            state, detail = "no_cable", s.tts_output     # 只开了监听那一路，麦克风没地方送
        mic, out = s.mic_device_name or tr("系统默认"), detail.split(" (")[0]
        if state == "ok" and mic_only:
            text = tr("现在：麦克风「{mic}」正在送到 {out}；同声传译关着，没有朗读。", mic=mic, out=out)  # noqa: E501
        elif on and not (s.tts_to_others or s.tts_monitor):
            text = tr("朗读的两个开关都关着，哪边都听不到。")
        elif state == "ok" and not s.tts_to_others:
            text = tr("朗读只在你这边播放，对方听不到。")
        elif state == "ok" and s.tts_passthrough:
            text = tr("现在：麦克风「{mic}」和朗读正在送到 {out}。", mic=mic, out=out)
        elif state == "ok":
            text = tr("现在：只有朗读送到 {out}。原声本软件不送，麦克风照常用于识别。", out=out)
        elif state == "no_cable" and not s.tts_output:
            text = tr("没找到虚拟声卡。装好 VB-CABLE（装完重启电脑），或在高级选项里指定输出设备。")
        elif state == "no_cable":
            text = tr("找不到输出设备「{name}」。", name=detail)
        elif state == "no_listen":
            text = tr("朗读只给你自己听，可是找不到播放设备「{name}」。", name=detail)
        elif state == "loop":
            text = tr("识别麦克风选的是虚拟声卡本身，朗读会被自己认回去。请把语音识别的麦克风换成真麦克风。")  # noqa: E501
        elif state == "error" and detail == "mic":
            text = tr("麦克风打不开或没有数据，正在重试。")
        elif state == "error":
            text = tr("音频设备打不开：{err}", err=detail)
        else:
            text = tr("正在准备…")
        self.state.setText(text)
        self._show_vrc_mic()
        self.cable_row.setVisible(state == "no_cable" and not s.tts_output)

    def _listening_text(self) -> str:
        """自己听的那一路放到了哪个设备；放不出来就说清为什么。"""
        pick = tr("播放设备在「发送与悬浮条」页选。")
        service = self.service
        state, name = service.listening if service is not None else ("off", "")
        name = name or tr("系统默认")
        if state == "ok":
            return tr("正在从「{name}」放给你听。", name=name) + "\n" + pick
        if state == "missing":
            return tr("你听不到朗读：找不到播放设备「{name}」。请重新选一个；刚插上的设备要重启软件才认得出来。", name=name) + "\n" + pick  # noqa: E501
        if state == "error":
            return tr("你听不到朗读：播放设备「{name}」打不开，正在重试。", name=name) + "\n" + pick
        return pick

    def _show_vrc_mic(self) -> None:
        """VRChat 那边选的麦克风：对不上给完整说明，朗读正常时说一声没问题。"""
        watch = self.ctx.mic_watch
        text = mic_text(watch.kind, watch.name)[1] if watch is not None else ""
        if not text and watch is not None and watch.name:
            key = ("VRChat 现在用的麦克风是「{name}」，没问题。"
                   if watch.name.startswith(CABLE_IN) else "VRChat 现在用的麦克风是「{name}」。")
            text = tr(key, name=watch.name)
        self.vrc_mic.setText(text)
        self.vrc_mic.setVisible(bool(text))

    # ---------- 动作 ----------
    def _output_name(self) -> str:
        """实际往哪个设备送（只留前半截名字）。"""
        name = self.ctx.settings.tts_output or tts_route.default_cable(
            [{"name": n} for n in self._outputs])
        return name.split(" (")[0] if name else tr("虚拟声卡（还没装）")

    def _show_raw(self, _key: str = "") -> None:
        s = self.ctx.settings
        through = bool(s.tts_passthrough or s.mic_passthrough_always)
        out = self._output_name()
        self.raw_voice.blockSignals(True)
        self.raw_voice.setItemText(0, tr("由本软件送到 {out}", out=out))
        self.raw_voice.setItemText(1, tr("本软件不送（在调音软件里自己混）"))
        self.raw_voice.setCurrentIndex(0 if through else 1)
        self.raw_voice.blockSignals(False)
        self.raw_always.setVisible(through)
        self.raw_always.setChecked(bool(s.mic_passthrough_always))

    def _raw_chosen(self) -> None:
        through = bool(self.raw_voice.currentData())
        s = self.ctx.settings
        s.tts_passthrough = through
        s.mic_passthrough_always = through and self.raw_always.isChecked()
        self.ctx.schedule_save()
        self._show_raw()
        self._passthrough()

    def _volume_moved(self) -> None:
        if self.service is not None:
            self.service.apply_volume()

    def _passthrough(self) -> None:
        if self.service is not None:
            self.service.sync()
        self._tick()

    def _enabled(self) -> None:
        if self.service is not None:
            self.service.sync()
        hotkeys = self.ctx.hotkeys
        if hotkeys is not None and hotkeys.listeners:
            hotkeys.sync_optional("tts_stop_hotkey")   # 停止朗读的热键只在朗读开着时占用
        self.reload_choices()
        s = self.ctx.settings
        if s.tts_enabled and s.tts_to_others and s.mode == "mute":
            self.ctx.flash(tr("朗读时需要保持开麦，请改用按键触发。"))

    def _open_voice_settings(self) -> None:
        """Windows 设置 → 时间和语言 → 语音（添加语音包的地方）。"""
        try:
            os.startfile("ms-settings:speech")
        except (OSError, AttributeError) as exc:
            self.ctx.flash(tr("打不开 Windows 设置：{err}", err=str(exc)[:60]))

    def _open_guide(self) -> None:
        if self.ctx.host is not None:
            show_tts_guide(self.ctx.host, self.ctx.flash)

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
            self.ctx.flash(tr("识别麦克风录到了朗读，会把朗读当成你说的话再翻一遍：换一个只收人声的真麦克风"))
        elif not (self.ctx.settings.tts_to_others or self.ctx.settings.tts_monitor):
            self.ctx.flash(tr("朗读的两个开关都关着，哪边都听不到。"))
        elif not self.ctx.settings.tts_to_others:
            self.ctx.flash(tr("测试通过：识别麦克风没录到朗读，不会自己翻译自己"))
        else:
            self.ctx.flash(tr("测试通过：朗读只送进了虚拟声卡，你的识别麦克风没录到它，不会自己翻译自己"))
