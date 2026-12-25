"""扬声器通道页：识别别人说的话、显示它的扬声器窗口，以及认出是谁。

一件事一张卡片，说明收在「?」里；直接写在页面上的只有会变的状态（没在运行、没下载……）。
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPoint, Qt, Slot
from PySide6.QtWidgets import QLabel, QMenu, QPushButton, QWidget

from ... import audio_process
from ...i18n import tr
from ...pin_model import PinStyle, default_size
from ...ui_common import OVERLAY_THEME_LABELS
from ..context import AppContext
from ..controllers import ensure_controllers
from ..forms import AutoOption, Card, FormBuilder, hbox, lang_options
from ..history.player import VolumeButton
from ..widgets.controls import Combo, Tip
from ..widgets.indicators import GATE_MIN_DB, ThresholdBar
from ..widgets.record_badge import RecordBadge
from ..widgets.speaker_device import ToneButton, app_label, device_scan, speaker_combo
from ..widgets.speaker_id import SpeakerIdCard
from ..widgets.turn_end_model import NameModelState, OverlapState, TurnEndModelRows
from . import Page, PageSpec

#: 下拉框里窗口标题最多露这么多字
TITLE_MAX = 36

# ---------- 「?」里的说明 ----------
CHANNEL_TIP = "识别电脑正在播放的声音（游戏里的对白、别人在语音里说的话），只显示在扬声器字幕或聊天窗口里，不会发进 VRChat 气泡。实时字幕的设置和麦克风共用「语音识别」页那一套；在那边关掉「实时字幕」，这里也会改成一整句说完再识别。"  # noqa: E501
DEVICE_TIP = "选「自动」时跟着系统默认的播放设备走：拔耳机、换默认设备会自动换过去，不用装虚拟声卡。开始和停止的热键在「通用与关于」页改。"  # noqa: E501
GATE_TIP = (
    "把竖条拖到「比背景音乐和底噪高、比对方说话低」的位置，低于竖条的声音不会被识别；拖到最左边就是不过滤。",
    "条的长度是正在播放的声音的实时音量（要开着扬声器识别才会动）。竖条左边的部分显示成灰色，表示这个音量会被当成静音丢掉。嘈杂环境里一句话被切成几段、或者一直切不开，多半是背景声一直高于「人声概率」的判定线：把阈值抬到刚好盖住背景声，句子就能按停顿正确断开。",
)
LANG_TIP = "左边是对方说的语言，选「自动」时由识别模型判断；右边是要翻成的语言，通常和麦克风那边相反。"  # noqa: E501
PARTIAL_TIP = "没说完的话也会先送去翻译，翻译请求会变多。用按量收费的翻译接口时，在意费用可以关掉。"
SAME_TIP = (
    "识别出来的话已经是目标语言时，不再送去翻译，原话直接显示。",
    "以前中文也会再「翻译」成中文，改几个字还要多等一会儿。拿不准是什么语言、或者一句里混着外语时，照常翻译。「屏幕翻译」和 VR 里框选的文字也按这个开关。",  # noqa: E501
)
FILLER_TIP = ("对方只应了一声、笑了几声时，字幕不动，正经话能多留一会儿；也不送去翻译。",
              "「对」「好」「不要」「啊？」这种有意思的照常显示。会话历史里都会记。")
DODGE_TIP = ("字幕挡住 VRChat 的打字框、菜单或别的窗口时，把鼠标移过去就能看见后面的东西，也点得到；移开或停几秒就恢复。",  # noqa: E501
             "只在锁定位置时有用。在游戏里转视角时不会变淡，VR 里没有。")
CALLED_TIP = (
    "对方说到你的名字时，那句字幕圈上金边、多停一会儿，再响一声。",
    "话说到一半就会提醒，不用等整句说完。中文按读音比，听成同音字也算；五个字母以上的英文名，听错一个字母也算。只在本机比对。桌面字幕、聊天窗口和 VR 字幕都有。",  # noqa: E501
)
WINDOW_TIP = "独占全屏的游戏会盖住字幕，把游戏改成无边框窗口。VR 里在「VR 头显」页选显示位置，选「跟着头」就固定在视野中下方。"  # noqa: E501
FOLLOW_TIP = "对方说话时字幕随声音左右移动，说完停在原处；分不出前后，背后的声音也在中间。多人同时说话时按最响的那个。鼠标放到字幕上，工具条里也有这个开关。"  # noqa: E501
FAR_TIP = "声音比这个数还小，就当成离得远：开着上面的开关时不识别，VR 字幕的方位箭头会加括号。数值越接近 0，被当成远的声音越多。"  # noqa: E501
TURN_TIP = (
    "停顿时先判断对方说完没有，没说完就继续等，最多等到下面设的时间。",
    "第一次用扬声器通道时自动下载一个约 8 MB 的模型，在本机运行。只在用本机识别、并且开着「实时字幕」时生效，Edge 在线识别用不上。判断不总是对的：说完了却被当成没说完时，这一句要等满「最多等多久」才定稿；这段时间里别人接话，两个人的话可能并成一句。嘈杂的房间里准确率会下降，觉得变慢就把时间调短，或者关掉。",  # noqa: E501
)
OVERLAP_TIP = (
    "有人插话、抢话时，提醒你这一句混了别人的话。",
    "用一个约 7 MB 的小模型在本机判断，不提取声纹、不保存声音，和说话人识别无关。只是标出来，不会把两个人的话拆开；两人同时说的部分，文字也可能不准。",  # noqa: E501
)
SPLIT_TIP = (
    "两个人站在不同方向、同时说话时，拆成两句分别识别和翻译，字幕各占一行。",
    "在本机处理，只在真有人抢话时才做，平时几乎不占 CPU。说话途中看到的还是混在一起的字，说完那一刻才分开。最多分成两个人；两人几乎在同一方向时效果不大。同时监听几个程序、或用 Edge 在线识别时不生效。",  # noqa: E501
)
NAMES_TIP = (
    "VRChat 会点亮正在说话的人的名牌边框。对方说话时隔一会儿看一眼 VRChat 窗口，读出亮着的名牌，和 VRChat 日志里的房间名单对上了才标，拿不准就不标。只听 VLC、PotPlayer 这类播放器时看的是播放器的窗口，只听别的程序时不看。第一次打开时自动下载约 30 MB 的图像识别模型（和「屏幕翻译」共用），还要开着房间名单；VRChat 窗口可以被别的窗口挡住，但不能最小化。截图不保存、不上传。",  # noqa: E501
    "同时开着「说话人识别」会更准：认得的声音以声音为准，说话的人名牌不在画面里时，不会标成站在后面的别人；名牌和声音对不上就不标。",
)
EVERY_TIP = "调短：短句不容易漏标，但更占 CPU；游戏卡就调长。认出的名字会记进会话历史；开着说话人识别时，同一个声音最近几句多半都对上同一个名字（至少两句），这个声音以后就用这个名字。"  # noqa: E501


class _SourceCombo(Combo):
    """展开时现扫一遍窗口：刚打开的程序不用点「刷新」。"""

    def __init__(self, parent: QWidget, refill: Callable[[], None]) -> None:
        super().__init__(parent)
        self._refill = refill

    def showPopup(self) -> None:
        self._refill()
        super().showPopup()


class _CheckMenu(QMenu):
    """勾选项点了不收起，可以接着勾下一个；点菜单外面或按 Esc 收起。"""

    def mouseReleaseEvent(self, event) -> None:
        action = self.actionAt(event.position().toPoint())
        if action is not None and action.isCheckable() and action.isEnabled():
            action.trigger()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        # 默认是先收起再打勾，收起时就读不到这一下了
        action = self.activeAction()
        if (event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and action is not None and action.isCheckable()):
            action.trigger()
            return
        super().keyPressEvent(event)


class SpeakerPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        _models, self.speaker = ensure_controllers(ctx)
        self._build_speaker()
        self._build_languages()
        self._build_window()
        self._build_look()
        self._build_place()
        self._build_called()
        self._build_split()
        self._build_crowd()
        self._build_names()
        self.speaker_id = SpeakerIdCard(ctx, self)
        self.speaker_id.form.add_full(RecordBadge(ctx, self.speaker_id))
        for card in self.speaker_id.cards:
            self.body.addWidget(card)
        self.anchors["voice_id"] = self.speaker_id.form.widgets["speaker_id_enabled"]
        self.body.addStretch(1)
        self.speaker.listening_changed.connect(self._on_listening)
        device_scan(ctx).changed.connect(self._show_default_output)
        ctx.settings_changed.connect(self._on_setting)
        self._show_view_rows()
        self._fill_sources()

    def _card(self, title: str, tip: Tip = "") -> tuple[Card, FormBuilder]:
        """接在上一张后面新开一张卡片。"""
        card = Card(title, parent=self, tip=tip)
        self.body.addWidget(card)
        return card, FormBuilder(self.ctx, card.grid, card)

    # ---------- 听什么 ----------
    def _build_speaker(self) -> None:
        card, form = self._card("扬声器通道（别人说的话）", CHANNEL_TIP)
        self.speaker_switch = form.check("speaker_enabled", "启用扬声器识别",
                                         on_change=lambda on: self.speaker.set_enabled(bool(on)))
        self.anchors["enable"] = self.speaker_switch
        self.speaker_device_combo = speaker_combo(self.ctx, card)
        refresh = QPushButton(tr("刷新"), card)
        refresh.setProperty("kind", "ghost")
        refresh.clicked.connect(self.refresh_speaker_devices)
        device_row = hbox(self.speaker_device_combo, refresh, ToneButton(self.ctx, card))
        device_row.setStretch(0, 1)
        self.source_combo = None
        if audio_process.supported():
            self.source_combo = _SourceCombo(card, self._fill_sources)
            self.source_combo.setAccessibleName(tr("监听来源"))
            self.source_combo.currentIndexChanged.connect(self._source_chosen)
            self.multi_btn = QPushButton(tr("多选"), card)
            self.multi_btn.setProperty("kind", "ghost")
            self.multi_btn.setToolTip(tr("同时听几个程序"))
            self.multi_btn.clicked.connect(lambda _c=False: self._open_multi())
            source_row = hbox(self.source_combo, self.multi_btn)
            source_row.setStretch(0, 1)
            form.add_row("监听来源", source_row)
        form.add_row("监听设备", device_row, tip=DEVICE_TIP)
        self.speaker_device_label = QLabel("", card)
        self.speaker_device_label.setProperty("role", "hint")
        self.speaker_device_label.setWordWrap(True)
        start = card.grid.count()
        form.add_row("", self.speaker_device_label)
        self.device_rows = form.widgets_since(start)
        self.meter = ThresholdBar(card)
        self.meter.set_threshold(self.ctx.settings.speaker_gate_db)
        self.meter.threshold_changed.connect(self._on_gate_moved)
        self.gate_label = QLabel("", card)
        self.gate_label.setProperty("role", "hint")
        self.gate_label.setMinimumWidth(56)
        self._show_gate_db(self.ctx.settings.speaker_gate_db)
        form.add_row("音量阈值", hbox(self.meter, self.gate_label), tip=GATE_TIP)

    # ---------- 语言与翻译 ----------
    def _build_languages(self) -> None:
        _card, form = self._card("语言与翻译")
        source = form.combo("speaker_source_lang", None, lang_options(True), translate=False,
                            width=150, search=True)
        AutoOption(self.ctx, source, "speaker_source_lang", f"auto {tr('自动')}")
        target = form.combo("speaker_target_lang", None, lang_options(False), translate=False,
                            width=150, search=True)
        form.add_row("源语言 → 目标语言", hbox(source, QLabel("→"), target, -1), tip=LANG_TIP)
        form.check("speaker_partial_translate", "边听边翻：对方话没说完先出译文",
                   on_change=lambda _on: self.speaker.restart(), tip=PARTIAL_TIP)
        form.check("skip_same_lang", "本来就是目标语言的话不翻译，直接显示原话", tip=SAME_TIP)
        form.check("skip_fillers", "只有「嗯」「哈哈」的话不上字幕", tip=FILLER_TIP)

    # ---------- 音量阈值 ----------
    def _show_gate_db(self, db: int) -> None:
        self.gate_label.setText(f"{int(db)} dB" if db > GATE_MIN_DB else tr("不过滤"))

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
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr("整个系统声音"), "")
        if len(audio_process.split_apps(wanted)) > 1:       # 多选出来的那一组
            combo.addItem(tr("只听 {name}", name=app_label(wanted)), wanted)
        for exe, title in self._source_apps():
            combo.addItem(self._with_title(tr("只听 {name}", name=app_label(exe)), exe, title), exe)
        combo.setCurrentIndex(max(0, combo.findData(wanted)))
        combo.blockSignals(False)
        self.speaker_device_combo.setEnabled(not wanted)
        self._show_default_output()

    def _source_apps(self) -> list[tuple[str, str]]:
        """能选的程序：(程序名, 窗口标题)。正在听的现在没窗口也留着，不然看不出实际在听什么。"""
        apps = {exe.lower(): (exe, title) for exe, title in audio_process.list_window_apps()}
        for exe in audio_process.split_apps(self.ctx.settings.speaker_process):
            # 存着的名字大小写可能和现在的不一样：以存的为准
            apps[exe.lower()] = (exe, apps.get(exe.lower(), ("", ""))[1])
        return [apps[key] for key in sorted(apps)]

    @staticmethod
    def _with_title(label: str, exe: str, title: str) -> str:
        if not title or title.lower() == app_label(exe).lower():
            return label
        short = title if len(title) <= TITLE_MAX else title[:TITLE_MAX - 1] + "…"
        return f"{label} — {short}"

    def multi_menu(self) -> QMenu:
        """勾几个程序一起听。收起菜单才生效：每勾一下就重开一次采集会断断续续。"""
        menu = _CheckMenu(self)
        chosen = {e.lower() for e in audio_process.split_apps(self.ctx.settings.speaker_process)}
        boxes = []
        for exe, title in self._source_apps():
            # & 在菜单里是快捷键标记，要写两个
            action = menu.addAction(self._with_title(app_label(exe), exe, title).replace("&", "&&"))
            action.setCheckable(True)
            action.setChecked(exe.lower() in chosen)
            boxes.append((exe, action))
        if not boxes:
            menu.addAction(tr("现在没有开着窗口的程序")).setEnabled(False)

        def apply() -> None:
            picked = audio_process.join_apps(exe for exe, action in boxes if action.isChecked())
            if {e.lower() for e in audio_process.split_apps(picked)} != chosen:
                self._set_source(picked)

        menu.aboutToHide.connect(apply)
        return menu

    def _open_multi(self) -> None:
        menu = self.multi_menu()
        menu.aboutToHide.connect(menu.deleteLater)      # 不用 exec()：VR 里会停住画面
        menu.popup(self.multi_btn.mapToGlobal(QPoint(0, self.multi_btn.height())))

    def _source_chosen(self, _index: int) -> None:
        assert self.source_combo is not None
        self._set_source(str(self.source_combo.currentData() or ""))

    def _set_source(self, apps: str) -> None:
        s = self.ctx.settings
        s.speaker_process = apps
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("speaker_process")
        if self.ctx.speaker is not None:
            self.ctx.speaker.restart()

    def _on_setting(self, key: str) -> None:
        if key in ("speaker_view", "subtitle_locked"):
            self._show_view_rows()
        if key == "speaker_preview":
            self._show_preview_button()
        if key == "speaker_process":
            self._fill_sources()
        if key == "spatial_arrow":
            self._show_far_rows()
        if key == "vrchat_roster_enabled":
            self._show_name_rows()

    # ---------- 有人叫我 ----------
    def _build_called(self) -> None:
        card, form = self._card("有人叫我时提醒", CALLED_TIP)
        words = form.entry("mention_words", "我的名字",
                           on_change=lambda _text: self._show_called_rows())
        words.setPlaceholderText(tr("名字、昵称，或别的想留意的词，用逗号隔开；空着就不提醒"))
        start = card.grid.count()
        form.check("mention_sound", "叫到我时响一声（只有自己听得到）",
                   on_change=lambda _on: self._show_called_rows())
        form.check("mention_haptic", "戴着头显时手柄也震两下")
        self.called_rows = form.widgets_since(start)
        start = card.grid.count()
        test = QPushButton(tr("试听"), card)
        test.clicked.connect(lambda: self.ctx.engine.bell.play() if self.ctx.engine else None)
        volume = VolumeButton(self.ctx.settings.mention_volume, card)
        volume.changed.connect(self._on_called_volume)
        form.add_row("提示音音量", hbox(volume, test, -1))
        self.called_sound_rows = form.widgets_since(start)
        self._show_called_rows()

    def _on_called_volume(self, value: float) -> None:
        self.ctx.settings.mention_volume = round(value, 2)
        self.ctx.schedule_save()

    def _show_called_rows(self) -> None:
        """没填名字时只留输入框那一行。"""
        s = self.ctx.settings
        on = bool(s.mention_words.strip())
        for widget in self.called_rows:
            widget.setVisible(on)
        for widget in self.called_sound_rows:
            widget.setVisible(on and s.mention_sound)

    # ---------- 断句 ----------
    def _build_split(self) -> None:
        card, form = self._card("断句")
        form.check("speaker_use_vad", "按人声断句（多人说话、有背景音乐时更准）")
        form.spin("speaker_vad_silence_ms", "句界静音", 200, 2000, 50, unit="ms",
                  tip="对方停顿超过这么久才算一句说完；话说到一半被切开就调大一点。语音识别用「OpenAI 兼容接口」时至少按 500 毫秒算，免得切得太碎、多花钱；接口在自己电脑或局域网里的不受影响。")  # noqa: E501
        form.check("speaker_turn_end", "听语气判断说完了没有（停下来想词时不切开）",
                   on_change=lambda on: self._turn_end_switched(bool(on)), tip=TURN_TIP)
        start = card.grid.count()
        form.spin("speaker_turn_wait_s", "最多等多久", 0.5, 5.0, 0.5, unit="秒",
                  on_change=lambda _v: self.turn_model.models.apply())
        self.turn_wait_rows = form.widgets_since(start)
        self.turn_model = TurnEndModelRows(self.ctx, card)
        form.add_full(self.turn_model)
        self._show_turn_wait()

    # ---------- 几个人同时说话 ----------
    def _build_crowd(self) -> None:
        card, form = self._card("几个人同时说话")
        form.check("speaker_overlap_mark", "一句里有几个人的声音时标「多人」",
                   on_change=lambda on: self.overlap_state.switched(bool(on)), tip=OVERLAP_TIP)
        form.check("speaker_split_voices", "几个人同时说话时，按声音方向分开识别（试验）",
                   on_change=self._split_switched, tip=SPLIT_TIP)
        self.overlap_state = OverlapState(self.ctx, card)
        form.add_full(self.overlap_state)

    def _split_switched(self, on: bool) -> None:
        self.overlap_state.switched(bool(on))
        self.speaker.restart()                      # 左右声道从开始听的那一刻存起

    def _show_turn_wait(self) -> None:
        for widget in self.turn_wait_rows:
            widget.setVisible(self.ctx.settings.speaker_turn_end)

    def _turn_end_switched(self, on: bool) -> None:
        self._show_turn_wait()
        self.turn_model.switched(on)

    # ---------- 扬声器窗口 ----------
    def _build_window(self) -> None:
        card, form = self._card("扬声器窗口", WINDOW_TIP)
        form.check("speaker_pin", "显示窗口（可拖到任意位置，下次打开回到原位）",
                   on_change=lambda _on: self.ctx.settings_changed.emit("speaker_pin"))
        view = form.combo("speaker_view", None,
                          [("subtitle", "屏幕字幕（像游戏里的对白）"), ("window", "聊天窗口")],
                          width=240,
                          on_change=lambda _v: self.ctx.settings_changed.emit("speaker_view"))
        self.preview_btn = QPushButton(card)
        self.preview_btn.setCheckable(True)
        self.preview_btn.toggled.connect(self.ctx.set_speaker_preview)
        self.anchors["subtitle"] = form.add_row("显示样式", hbox(view, self.preview_btn, -1))
        start = card.grid.count()           # 字幕的其余样式在字幕旁边的面板里调
        form.check("subtitle_locked", "锁定位置（锁定后鼠标点不到字幕；关掉就能拖）",
                   on_change=lambda _v: self.ctx.settings_changed.emit("subtitle_locked"))
        self.subtitle_rows = form.widgets_since(start)
        start = card.grid.count()
        form.check("subtitle_dodge", "鼠标指到字幕上时，字幕变淡", tip=DODGE_TIP,
                   on_change=lambda _v: self.ctx.settings_changed.emit("subtitle_dodge"))
        self.dodge_rows = form.widgets_since(start)
        form.check("speaker_show_mic", "把我说的话也显示进来（麦克风识别的结果）",
                   on_change=lambda _on: self.ctx.settings_changed.emit("speaker_show_mic"))

    def _build_look(self) -> None:
        """聊天窗口的样式：窗口右上角齿轮改的也是这几项，两处共用同一批字段。"""
        self.look_card, form = self._card("聊天窗口外观",
                                          "要给对方的话加拼音或日语读音，到「注音」页打开。")
        self.look_form = form
        form.spin("speaker_pin_font_size", "窗口字号", 8, 32, 1)
        form.spin("speaker_pin_line_height", "窗口行高", 12, 64, 2, unit="px")
        form.transparency("speaker_pin_opacity", "背景透明度")
        form.spin("speaker_pin_history_limit", "窗口历史条数（0=无限）", 0, 9999, 10, unit="条")
        form.combo("speaker_pin_theme", "窗口配色",
                   [(k, OVERLAY_THEME_LABELS[k]) for k in ("auto", "dark", "light")], width=180)
        form.check("speaker_pin_show_time", "窗口里显示时间戳")
        form.check("speaker_show_name", "显示说话人",
                   on_change=lambda _on: self.ctx.settings_changed.emit("speaker_show_name"))
        form.check("speaker_show_lang", "说话人前标语言（EN / CN / JP …）",
                   on_change=lambda _on: self.ctx.settings_changed.emit("speaker_show_lang"))
        form.check("speaker_pin_color_text", "文字用说话人的颜色",
                   on_change=lambda _on: self.ctx.settings_changed.emit("speaker_pin_color_text"))
        form.check("speaker_pin_show_scrollbar", "窗口里显示滚动条")
        reset = QPushButton(tr("恢复默认样式与尺寸"), self.look_card)
        reset.setProperty("kind", "ghost")
        reset.clicked.connect(self._reset_pin_style)
        holder = QWidget(self.look_card)
        holder.setLayout(hbox(reset, -1))
        form.add_full(holder)

    # ---------- 声音方位与远近 ----------
    def _build_place(self) -> None:
        card, form = self._card("声音方位与远近")
        self.place_form = form
        form.check("spatial_mark", "字幕跟着声音方位走（左边的人说话，字幕就在屏幕左边）",
                   on_change=lambda _on: self.ctx.settings_changed.emit("spatial_mark"),
                   tip=FOLLOW_TIP)
        form.check("spatial_arrow", "VR 字幕前面用箭头标出声音在哪边",
                   on_change=lambda _on: self.ctx.settings_changed.emit("spatial_arrow"))
        self.subtitle_rows += form.widgets_since(0)
        form.check("spatial_far_skip", "声音太远就不识别（省算力，少认碎话）",
                   on_change=lambda _on: self._show_far_rows())
        start = card.grid.count()
        form.spin("spatial_far_db", "「远」的电平线", -90, -10, 2, unit="dB", tip=FAR_TIP)
        self.far_rows = form.widgets_since(start)
        self._show_far_rows()

    def _show_far_rows(self) -> None:
        """这条线只有跳过远处的声音、给箭头加括号时用得上。"""
        s = self.ctx.settings
        for widget in self.far_rows:
            widget.setVisible(s.spatial_far_skip or s.spatial_arrow)

    # ---------- 看名牌认人 ----------
    def _build_names(self) -> None:
        card, form = self._card("看名牌认人", NAMES_TIP)
        self.names_form = form
        form.check("spatial_read_name", "看名牌标出是谁在说话（试验）",
                   on_change=self._names_switched)
        self.name_model = NameModelState(self.ctx, card)
        form.add_full(self.name_model)
        self.roster_off = QWidget(card)
        note = QLabel(tr("房间名单没开，认不出名牌。"), self.roster_off)
        note.setProperty("role", "hint")
        turn_on = QPushButton(tr("去开启"), self.roster_off)
        turn_on.setProperty("kind", "link")
        turn_on.clicked.connect(lambda _c=False: self.ctx.navigate.emit("history/setup"))
        self.roster_off.setLayout(hbox(note, turn_on, -1))
        form.add_full(self.roster_off)
        start = card.grid.count()
        form.spin("spatial_name_every_s", "隔多久看一次名牌", 0.2, 3.0, 0.1, unit="秒",
                  tip=EVERY_TIP)
        self.name_rows = form.widgets_since(start)
        self._show_name_rows()

    def _show_name_rows(self) -> None:
        """开着才显示的几行；还缺什么（模型、房间名单）就直接说出来，不然像是没反应。"""
        s = self.ctx.settings
        for widget in self.name_rows:
            widget.setVisible(s.spatial_read_name)
        self.name_model.refresh()
        self.roster_off.setVisible(s.spatial_read_name and not s.vrchat_roster_enabled)

    def _names_switched(self, on: bool) -> None:
        """名字标在「显示说话人」那个位置：它关着的话，认出来了也看不到，一起打开。"""
        self._show_name_rows()
        self.name_model.switched(on)
        s = self.ctx.settings
        if on and not s.speaker_show_name:
            s.speaker_show_name = True
            self.ctx.schedule_save()
            self.ctx.settings_changed.emit("speaker_show_name")

    def _show_view_rows(self) -> None:
        subtitle = self.ctx.settings.speaker_view == "subtitle"
        for widget in self.subtitle_rows:
            widget.setVisible(subtitle)
        for widget in self.dodge_rows:
            widget.setVisible(subtitle and self.ctx.settings.subtitle_locked)
        self.look_card.setVisible(not subtitle)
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
        self._show_name_rows()              # 可能刚在别的页下好模型、打开了名单
        self._fill_sources()

    @Slot()
    def _show_default_output(self) -> None:
        """现在实际在听哪里；没什么要说的（选中的程序都开着、设备是自己挑的）就不占这一行。"""
        only = self.ctx.settings.speaker_process
        if only and audio_process.supported():
            running: list[str] = []
            missing: list[str] = []
            for exe in audio_process.split_apps(only):
                (missing if audio_process.find_pid(exe) is None else running).append(exe)
            parts = []
            if running and missing:
                parts.append(tr("只识别 {name} 发出的声音。",
                                name=app_label(audio_process.join_apps(running))))
            if missing:
                parts.append(tr("{name} 没在运行，打开后自动接上。",
                                name=app_label(audio_process.join_apps(missing))))
            text = " ".join(parts)
        else:
            name = device_scan(self.ctx).default_name
            chosen = self.ctx.settings.speaker_device_name
            text = tr("默认输出：{name}").format(name=name) if name and not chosen else ""
        self.speaker_device_label.setText(text)
        for widget in self.device_rows:
            widget.setVisible(bool(text))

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
        s.speaker_show_lang = fresh.show_lang
        s.speaker_pin_color_text = fresh.color_text
        s.speaker_pin_history_limit = fresh.history_limit
        s.speaker_pin_width = width
        s.speaker_pin_height = height
        self.look_form.reload()
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("speaker_pin_width")   # 开着的窗口立刻跟着变
        self.ctx.flash(tr("扬声器窗口已恢复默认样式与尺寸"))
