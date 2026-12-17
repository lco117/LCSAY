"""扬声器通道页：识别别人说的话、显示它的扬声器窗口，以及认出是谁。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Slot
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ... import audio_process
from ...i18n import tr
from ...pin_model import PinStyle, default_size
from ...ui_common import OVERLAY_THEME_LABELS
from ..context import AppContext
from ..controllers import ensure_controllers
from ..forms import AutoOption, Card, FormBuilder, hbox, lang_options
from ..widgets.controls import Combo
from ..widgets.indicators import GATE_MIN_DB, ThresholdBar
from ..widgets.record_badge import RecordBadge
from ..widgets.speaker_device import ToneButton, app_label, device_scan, speaker_combo
from ..widgets.speaker_id import SpeakerIdCard
from . import Page, PageSpec

#: 下拉框里窗口标题最多露这么多字
TITLE_MAX = 36


class _SourceCombo(Combo):
    """展开时现扫一遍窗口：刚打开的程序不用点「刷新」。"""

    def __init__(self, parent: QWidget, refill: Callable[[], None]) -> None:
        super().__init__(parent)
        self._refill = refill

    def showPopup(self) -> None:
        self._refill()
        super().showPopup()


class SpeakerPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        _models, self.speaker = ensure_controllers(ctx)
        self._build_speaker()
        self._build_window()
        self._build_split()
        self._build_relay()
        self.speaker_id = SpeakerIdCard(ctx, self)
        self.speaker_id.form.add_full(RecordBadge(ctx, self.speaker_id))
        self.body.addWidget(self.speaker_id)
        self.body.addWidget(self.speaker_id.model_card)
        self.body.addWidget(self.speaker_id.room_card)
        self.anchors["voice_id"] = self.speaker_id.form.widgets["speaker_id_enabled"]
        self.anchors["roster"] = self.speaker_id.roster_switch
        self.body.addStretch(1)
        self.speaker.listening_changed.connect(self._on_listening)
        device_scan(ctx).changed.connect(self._show_default_output)
        ctx.settings_changed.connect(self._on_setting)
        self._fill_sources()
        self._show_default_output()

    # ---------- 识别 ----------
    def _build_speaker(self) -> None:
        card = Card("扬声器通道（别人说的话）",
                    "识别电脑正在播放的声音，只显示在扬声器字幕里，不进 VRChat 气泡。", more='采集电脑正在播放的声音（游戏对白、别人在语音里说的话），识别结果只显示在扬声器字幕（或聊天窗口）里，不进 VRChat 气泡。它跟着系统默认播放设备走，不需要装虚拟声卡。这条通道和麦克风走**同一套**实时字幕配置（重识别间隔、单句窗口两处设置共用；定稿静音用下面的「句界静音」），字幕只显示已经确定的部分，一句定稿就送进翻译，同时继续听下一句；关掉「语音识别」页的「实时字幕」会退回整段识别。',  # noqa: E501
                    parent=self)
        self.speaker_card = card
        form = FormBuilder(self.ctx, card.grid, card)
        self.speaker_switch = form.check("speaker_enabled", "启用扬声器识别",
                                         on_change=lambda on: self.speaker.set_enabled(bool(on)))
        self.anchors["enable"] = self.speaker_switch
        self.speaker_device_combo = speaker_combo(self.ctx, card)
        refresh = QPushButton(tr("刷新"), card)
        refresh.setProperty("kind", "ghost")
        refresh.clicked.connect(self.refresh_speaker_devices)
        self.speaker_device_label = QLabel("", card)
        self.speaker_device_label.setProperty("role", "hint")
        self.speaker_device_label.setWordWrap(True)
        device_row = hbox(self.speaker_device_combo, refresh, ToneButton(self.ctx, card))
        device_row.setStretch(0, 1)
        self.source_combo = None
        if audio_process.supported():
            self.source_combo = _SourceCombo(card, self._fill_sources)
            self.source_combo.setAccessibleName(tr("监听来源"))
            self.source_combo.currentIndexChanged.connect(self._source_chosen)
            form.add_row("监听来源", self.source_combo)
        form.add_row("监听设备", device_row)
        form.add_row("", self.speaker_device_label)
        source = form.combo("speaker_source_lang", None, lang_options(True), translate=False,
                            width=150, search=True)
        AutoOption(self.ctx, source, "speaker_source_lang", f"auto {tr('自动')}")
        target = form.combo("speaker_target_lang", None, lang_options(False), translate=False,
                            width=150, search=True)
        form.add_row("源语言 → 目标语言", hbox(source, QLabel("→"), target, -1))
        self.meter = ThresholdBar(card)
        self.meter.set_threshold(self.ctx.settings.speaker_gate_db)
        self.meter.threshold_changed.connect(self._on_gate_moved)
        self.gate_label = QLabel("", card)
        self.gate_label.setProperty("role", "hint")
        self.gate_label.setMinimumWidth(56)
        self._show_gate_db(self.ctx.settings.speaker_gate_db)
        form.add_row("音量阈值", hbox(self.meter, self.gate_label))
        form.hint("把竖条拖到「比背景音乐和底噪高、比对方说话低」的位置，低于竖条的声音不会被识别；拖到最左边就是不过滤。",
                  more="条的长度是正在播放的声音的实时音量（要开着扬声器识别才会动）。竖条左边的部分显示成灰色，表示这个音量会被当成静音丢掉。嘈杂环境里一句话被切成几段、或者一直切不开，多半是背景声一直高于「人声概率」的判定线：把阈值抬到刚好盖住背景声，句子就能按停顿正确断开。")
        form.hint("热键在「通用与关于」页改；跟随系统默认播放设备。",
                  more='触发热键在「通用与关于」页配置。采集走 WASAPI 回环，跟随系统默认播放设备，所以不提供驱动选择：拔耳机或换默认设备时自动换到新设备。源语言选「自动」由识别模型判断对方说的是什么语言，目标语言才是翻成什么语言（通常与麦克风相反）。')  # noqa: E501
        self.body.addWidget(card)

    # ---------- 音量阈值 ----------
    def _show_gate_db(self, db: int) -> None:
        self.gate_label.setText(f"{int(db)} dB" if db > GATE_MIN_DB else tr("关闭"))

    def _on_gate_moved(self, db: int) -> None:
        self.ctx.settings.speaker_gate_db = int(db)
        self._show_gate_db(db)
        self.ctx.schedule_save()

    def on_state(self, state: dict) -> None:
        info = state.get("speaker") or {}
        listening = info.get("phase") == "recording"
        self.meter.set_rms(float(info.get("rms") or 0.0) if listening else None)

    # ---------- 听哪个来源 ----------
    def _fill_sources(self) -> None:
        combo = self.source_combo
        if combo is None:
            return
        wanted = self.ctx.settings.speaker_process
        titles = dict(audio_process.list_window_apps())
        exes = list(titles)
        # 记着的程序现在没窗口也得留着，不然框里显示的就不是实际在听的
        if wanted and wanted.lower() not in {e.lower() for e in exes}:
            exes.append(wanted)
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr("整个系统声音"), "")
        for exe in sorted(exes, key=str.lower):
            name, title = app_label(exe), titles.get(exe, "")
            label = tr("只听 {name}", name=name)
            if title and title.lower() != name.lower():
                short = title if len(title) <= TITLE_MAX else title[:TITLE_MAX - 1] + "…"
                label = f"{label} — {short}"
            # 存着的名字大小写可能和现在的不一样
            combo.addItem(label, wanted if exe.lower() == wanted.lower() else exe)
        combo.setCurrentIndex(max(0, combo.findData(wanted)))
        combo.blockSignals(False)
        self.speaker_device_combo.setEnabled(not wanted)
        self._show_default_output()

    def _source_chosen(self, _index: int) -> None:
        assert self.source_combo is not None
        s = self.ctx.settings
        s.speaker_process = str(self.source_combo.currentData() or "")
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("speaker_process")
        if self.ctx.speaker is not None:
            self.ctx.speaker.restart()

    def _on_setting(self, key: str) -> None:
        if key == "speaker_view":
            self._show_view_rows()
        if key == "speaker_preview":
            self._show_preview_button()
        if key == "speaker_process":
            self._fill_sources()

    # ---------- 软件声音送进 VB-CABLE ----------
    def _build_relay(self) -> None:
        card = Card("软件声音送进 VB-CABLE", parent=self)
        self.relay_card = card
        form = FormBuilder(self.ctx, card.grid, card)
        form.hint("让别人在 VRChat 里听到这个软件放的声音（比如网易云）：把 VRChat 的麦克风设成 "
                  "CABLE Output，下面给软件选「同时送进 CABLE」。软件本来的声音还从耳机里响。")
        self.relay_box = QWidget(card)
        self.relay_rows = QVBoxLayout(self.relay_box)
        self.relay_rows.setContentsMargins(0, 0, 0, 0)
        self.relay_rows.setSpacing(6)
        form.add_full(self.relay_box)
        form.spin("relay_gain", "送进 CABLE 的音量", 0, 200, 5, unit="%",
                  on_change=lambda _v: self._relay_apply())
        refresh = QPushButton(tr("刷新软件列表"), card)
        refresh.clicked.connect(self._fill_relay)
        mixer = QPushButton(tr("打开 Windows 音量合成器"), card)
        mixer.setToolTip(
            tr("想让某个软件只走 CABLE、耳机里不响：在这里把它的输出设备改成 CABLE Input"))
        mixer.clicked.connect(self._open_mixer)
        buttons = QWidget(card)
        row = hbox(refresh, mixer, -1)
        buttons.setLayout(row)
        form.add_full(buttons)
        if not audio_process.supported():
            card.setEnabled(False)
        self.body.addWidget(card)
        self._fill_relay()

    def _fill_relay(self) -> None:
        while self.relay_rows.count():
            item = self.relay_rows.takeAt(0)
            if item is not None and item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()
        chosen = list(self.ctx.settings.relay_apps)
        titles = dict(audio_process.list_window_apps())
        exes = list(titles)
        for exe in chosen:                              # 选过的软件没开着也得留着
            if exe.lower() not in {e.lower() for e in exes}:
                exes.append(exe)
        if not exes:
            empty = QLabel(tr("现在没有开着窗口的软件"), self.relay_box)
            empty.setProperty("role", "hint")
            self.relay_rows.addWidget(empty)
        for exe in sorted(exes, key=str.lower):
            row = QWidget(self.relay_box)
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(QLabel(app_label(exe), row), 1)
            box = Combo(row)
            box.addItem(tr("只走耳机（不送）"), False)
            box.addItem(tr("同时送进 CABLE"), True)
            on = exe.lower() in {x.lower() for x in chosen}
            box.setCurrentIndex(1 if on else 0)
            box.currentIndexChanged.connect(
                lambda _i, e=exe, b=box: self._relay_chosen(e, bool(b.currentData())))
            line.addWidget(box)
            self.relay_rows.addWidget(row)

    def _relay_chosen(self, exe: str, on: bool) -> None:
        s = self.ctx.settings
        rest = [x for x in s.relay_apps if x.lower() != exe.lower()]
        s.relay_apps = [*rest, exe] if on else rest
        self.ctx.schedule_save()
        self._relay_apply()

    def _relay_apply(self) -> None:
        engine = self.ctx.engine
        if engine is not None:
            engine.relay.apply()
            if engine.relay.error:
                self.ctx.flash(engine.relay.error)

    def _open_mixer(self) -> None:
        import os

        if os.name == "nt":
            os.startfile("ms-settings:apps-volume")

    # ---------- 断句与边听边翻 ----------
    def _build_split(self) -> None:
        card = Card("断句与边听边翻", parent=self)
        form = FormBuilder(self.ctx, card.grid, card)
        form.check("speaker_partial_translate", "边听边翻：对方话没说完先出译文",
                   on_change=lambda _on: self.speaker.restart())
        form.check("speaker_use_vad", "按人声断句（多人说话、有背景音乐时更准）")
        form.spin("speaker_vad_silence_ms", "句界静音", 200, 2000, 50, unit="ms")
        form.hint("对方停顿超过这么久才算一句说完；话说到一半被切开就调大一点。")
        self.body.addWidget(card)

    # ---------- 扬声器窗口 ----------
    def _build_window(self) -> None:
        card = Card("扬声器窗口", parent=self)
        self.window_card = card
        form = FormBuilder(self.ctx, card.grid, card)
        self.window_form = form
        form.check("speaker_pin", "显示窗口（可拖到任意位置，下次打开回到原位）",
                   on_change=lambda _on: self.ctx.settings_changed.emit("speaker_pin"))
        form.check("speaker_show_mic", "把我说的话也显示进来（麦克风识别的结果）",
                   on_change=lambda _on: self.ctx.settings_changed.emit("speaker_show_mic"))
        form.combo("speaker_view", "显示样式",
                   [("subtitle", "屏幕字幕（像游戏里的对白）"), ("window", "聊天窗口")], width=240,
                   on_change=lambda _v: self.ctx.settings_changed.emit("speaker_view"))
        self.preview_btn = QPushButton(card)
        self.preview_btn.setCheckable(True)
        self.preview_btn.toggled.connect(self.ctx.set_speaker_preview)
        style_row = form.add_row("样式", self.preview_btn, stretch=False)
        self.anchors["subtitle"] = style_row
        self._build_subtitle_rows(card, form)
        window_start = card.grid.count()
        form.hint("要给对方的话加拼音或日语读音，到「注音」页打开。")
        # 扬声器窗口的显示配置：窗口右上角齿轮改的也是这几项，两处共用同一批字段
        form.spin("speaker_pin_font_size", "窗口字号", 8, 32, 1)
        form.spin("speaker_pin_line_height", "窗口行高", 12, 64, 2, unit="px")
        form.transparency("speaker_pin_opacity", "背景透明度")
        form.spin("speaker_pin_history_limit", "窗口历史条数（0=无限）", 0, 9999, 10, unit="条")
        form.combo("speaker_pin_theme", "窗口配色",
                   [(k, OVERLAY_THEME_LABELS[k]) for k in ("auto", "dark", "light")], width=180)
        form.check("speaker_pin_show_time", "窗口里显示时间戳")
        form.check("speaker_show_name", "显示说话人",
                   on_change=lambda _on: self.ctx.settings_changed.emit("speaker_show_name"))
        form.check("speaker_pin_show_scrollbar", "窗口里显示滚动条")
        reset = QPushButton(tr("恢复默认样式与尺寸"), card)
        reset.setProperty("kind", "ghost")
        reset.clicked.connect(self._reset_pin_style)
        holder = QWidget(card)
        holder.setLayout(hbox(reset, -1))
        form.add_full(holder)
        self.window_rows = form.widgets_since(window_start)
        self.body.addWidget(card)
        self._show_view_rows()

    def _build_subtitle_rows(self, card: Card, form: FormBuilder) -> None:
        """页面上只留开关和「调样式」；其余样式项在字幕旁边的面板里调。"""
        start = card.grid.count()
        form.check("subtitle_locked", "锁定位置（锁定后鼠标点不到字幕；关掉就能拖）",
                   on_change=lambda _v: self.ctx.settings_changed.emit("subtitle_locked"))
        form.hint("独占全屏的游戏会盖住字幕，把游戏改成无边框窗口。VR 里在「VR 头显」页选显示位置，选「跟着头」就固定在视野中下方。")  # noqa: E501
        self.subtitle_rows = form.widgets_since(start)

    def _show_view_rows(self) -> None:
        subtitle = self.ctx.settings.speaker_view == "subtitle"
        for widget in self.subtitle_rows:
            widget.setVisible(subtitle)
        for widget in self.window_rows:
            widget.setVisible(not subtitle)
        self._show_preview_button()

    def _show_preview_button(self) -> None:
        on = self.ctx.speaker_preview
        self.preview_btn.blockSignals(True)
        self.preview_btn.setChecked(on)
        self.preview_btn.blockSignals(False)
        subtitle = self.ctx.settings.speaker_view == "subtitle"
        self.preview_btn.setText(tr("结束预览") if on else
                                 tr("调样式") if subtitle else tr("预览"))

    def hideEvent(self, event) -> None:
        self.ctx.set_speaker_preview(False)     # 离开这一页就结束预览
        super().hideEvent(event)

    def refresh_speaker_devices(self) -> None:
        device_scan(self.ctx).request(again=True)
        self._fill_sources()

    def on_shown(self) -> None:
        self.speaker_id.refresh()
        self._fill_sources()

    @Slot()
    def _show_default_output(self) -> None:
        only = self.ctx.settings.speaker_process
        if only and audio_process.supported():
            if audio_process.find_pid(only) is None:
                text = tr("{name} 没在运行，打开后自动接上。", name=app_label(only))
            else:
                text = tr("只识别 {name} 发出的声音。", name=app_label(only))
        else:
            name = device_scan(self.ctx).default_name
            text = tr("默认输出：{name}").format(name=name) if name else ""
        self.speaker_device_label.setText(text)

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
        s.speaker_show_name = fresh.show_speaker
        s.speaker_pin_history_limit = fresh.history_limit
        s.speaker_pin_width = width
        s.speaker_pin_height = height
        self.window_form.reload()
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("speaker_pin_width")   # 开着的窗口立刻跟着变
        self.ctx.flash(tr("扬声器窗口已恢复默认样式与尺寸"))
