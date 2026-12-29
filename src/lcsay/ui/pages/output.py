"""发送与悬浮条页：VRChat 气泡（OSC 与翻页）、语音输入法、剪贴板与自动粘贴、声音输出、底部悬浮条。
"""

from __future__ import annotations

from functools import partial

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ... import audio_process, bubble_layout, chime, chunking, soundpad
from ...i18n import tr
from ...ui_common import (
    CLIP_MODE_LABELS,
    OVERLAY_SIZE_LABELS,
    OVERLAY_THEME_LABELS,
    PASTE_WHEN_LABELS,
)
from ..context import AppContext
from ..controllers import ensure_controllers
from ..forms import Card, FormBuilder, hbox
from ..history.player import VolumeButton, fill_output_combo, output_combo
from ..widgets.bubble_preview import BubblePreview
from ..widgets.cable_button import ensure_cable
from ..widgets.controls import Combo, HelpDot, ToggleSwitch
from ..widgets.hotkey_edit import HotkeyField
from ..widgets.local_api_card import LocalApiCard
from ..widgets.segment_row import SegmentRow
from ..widgets.speaker_device import app_label
from ..widgets.stop_picker import StopPicker
from ..widgets.var_colors import VariableHighlighter
from . import Page, PageSpec

#: 「语音输入法」卡片里两个开关的「?」
PASTE_TIP = (
    "识别定下来几个字，就先贴几个字到你正在打字的窗口，不等一句说完。贴的是原文，也不等翻译；翻译和气泡照常。",
    "打开后，底部悬浮条会一直留着，多出麦克风按钮和齿轮，可以拖到别处；点 × 就停止粘贴。托盘图标的菜单里也能开关。",  # noqa: E501
    "它会替你按 Ctrl+V：焦点在游戏里时，按键会发给游戏。剪贴板里原来的内容会被换掉。焦点在 LCSAY 自己的窗口上时只复制、不粘贴。识别有时会回头改前面的字，已经贴出去的不会跟着改。用「按住说话」、热键又带 Ctrl / Alt / Shift 时，松手后才会贴。用 Edge 在线识别时，它没说完的字不带标点，所以等一句说完才贴。打开后，「剪贴板」里的「自动粘贴」会停用，免得贴两遍。",  # noqa: E501
    "点悬浮条时，光标还留在你正在打字的窗口里。这时它会挡住自己那一小块地方的鼠标，也不显示「最近说的几句」，不会自动收起。关掉「显示底部悬浮条」的话，它也不出来。",
)
SAME_WINDOW_TIP = "关着时，字贴进你当时正在用的窗口。打开后，一句话开头贴在哪个窗口，剩下的也只贴在哪：切走了先留着，悬浮条上会提示，1 分钟内切回来就接着贴；切走后直接说新的一句，新的贴进新窗口，上一句剩下的不要了。"  # noqa: E501
AUTOSTOP_TIP = "只管按一下开始的录音。「按住说话」松手就停；跟着游戏里开关麦时，由游戏里的麦克风决定。"  # noqa: E501

#: VRChat 气泡里放什么：(键, 按钮文字)
FORMATS = (
    ("both", "译文 (原文)"),
    ("translation", "只发译文"),
    ("source_first", "原文 (译文)"),
    ("original", "只发原文"),
    ("custom", "自定义"),
)

#: 译文和原文中间隔什么：(键, 按钮文字, 模板里的写法)
#: 「插入变量」菜单：(分组, ((占位符, 名字), …))。看板的其它变量手打也能用
VARIABLES = (
    ("这句话", (("translation1", "第一种译文"), ("translation2", "第二种译文"),
              ("original", "原文"))),
    ("读音", (("pinyin_reading", "译文拼音"), ("romanized_reading", "译文罗马字"),
            ("hiragana_reading", "译文平假名"), ("original_pinyin_reading", "原文拼音"),
            ("original_romanized_reading", "原文罗马字"),
            ("original_hiragana_reading", "原文平假名"))),
    ("常用", (("time", "当前时间"), ("song", "歌名"), ("artist", "歌手"), ("world", "世界名"),
            ("players", "房间人数"), ("to_lang", "翻译成的语言"))),
)

#: 译文和原文中间隔什么：(键, 按钮文字, 模板里的写法)
SEPARATORS = (("newline", "换行", "\\n"), ("space", "空格", " "), ("none", "直接接着", ""))


CHIME_TIP = ("VRChat 的气泡本身没有声音，这是软件自己在本机放的：默认一声很短的「啵」，"
             "也可以导入自己的音频（wav / mp3 / flac / ogg，长短不限）。"
             "选「自己 + VB-CABLE」时，别人在 VRChat 里也听得到。")


class TemplateEdit(QPlainTextEdit):
    """气泡模板的输入框：回车就是换行；点到别处（失去焦点）算改完。"""

    finished = Signal()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.finished.emit()


class OutputPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self.forms: list[FormBuilder] = []

        # ---- VRChat 气泡（含分页） ----
        card = Card("VRChat 气泡", parent=self)
        form = self._form(card)
        form.check("osc_enabled", "发送到 VRChat chatbox（OSC）",
                   on_change=lambda _on: ctx.settings_changed.emit("osc_enabled"))
        form.check("osc_translation", "翻译气泡发进 VRChat")
        form.check("osc_board", "气泡看板发进 VRChat")
        host = form.entry("osc_host", None, width=160)
        port = form.spin("osc_port", None, 1, 65535, 1, width=90)
        self.osc_guide_btn = QPushButton(tr("开启步骤"), card)
        self.osc_guide_btn.clicked.connect(self._open_osc_guide)
        form.add_row("OSC 地址 / 端口",
                     hbox(host, QLabel(":"), port, 12, self.osc_guide_btn, -1))
        self.anchors["osc"] = card
        form.hint("VRChat 里要先打开 OSC。",
                  more='VRChat 侧要开：动作菜单（按 R）→ 选项 → OSC → 开启（英文界面叫 Action Menu → Options → OSC → Enabled）。气泡单条硬限 144 字符。')  # noqa: E501
        self.body.addWidget(card)

        # ---- 发什么：一条气泡里放哪些内容 ----
        card = Card("翻译气泡里发什么", parent=self)
        form = self._form(card)
        self.format_row = SegmentRow([(key, tr(label)) for key, label in FORMATS], card)
        self.format_row.picked.connect(self._on_format)
        form.add_row("发什么", self.format_row, stretch=False)
        self.separator_row = SegmentRow(
            [(key, tr(label)) for key, label, _sep in SEPARATORS] + [("custom", tr("自定义"))],
            card)
        self.separator_row.picked.connect(self._on_separator)
        form.add_row("中间怎么隔", self.separator_row, stretch=False)
        self.reading_row = SegmentRow(
            [(key, tr(label)) for key, label, _sep in SEPARATORS] + [("custom", tr("自定义"))],
            card)
        self.reading_row.picked.connect(self._on_reading_separator)
        form.add_row("读音怎么隔", self.reading_row, stretch=False)
        self.template_edit = TemplateEdit(card)
        self.template_edit.setFixedHeight(160)
        self.template_edit.setTabChangesFocus(True)
        VariableHighlighter(self.template_edit)
        self.template_edit.finished.connect(self._on_template)
        self.template_edit.textChanged.connect(self._on_typing)    # 按钮边打边跟着变
        self.variable_button = QPushButton(tr("插入变量"), card)
        self.variable_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # 别把输入框里的光标弄丢
        self.variable_button.clicked.connect(self._open_variables)
        self.preview = BubblePreview(self.ctx, card)
        self.preview.changed.connect(self._show_format)           # 换了语言、开关，框跟着换
        left = QVBoxLayout()
        left.addWidget(self.template_edit)
        left.addLayout(hbox(self.variable_button, -1))
        left.addStretch(1)
        both = QHBoxLayout()
        both.setSpacing(12)
        both.addLayout(left, 1)
        both.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignTop)
        form.add_row("气泡长这样", both)
        form.hint("点「插入变量」挑内容，可以加符号，回车换行。",
                  more="框里写什么，气泡就发什么。比如「{original} - {translation1}」，"
                       "或第一行「💬{translation1}」、第二行「({original})」。"
                       "某一项是空的时，它旁边的括号和连接符号会一起去掉。"
                       "手改过之后读音只看框里有没有写读音变量。")
        self._build_chime(card, form)
        self.preview.follow_settings()
        self._show_format()
        self.ctx.scene_applied.connect(self._show_format)
        self.body.addWidget(card)

        # ---- 怎么发：翻好的句子怎么拼成气泡、停多久 ----
        card = Card("气泡怎么拼、停多久", parent=self)
        form = self._form(card)
        form.spin("batch_sentences", "一条气泡最多放几句（并条）", 1, 5, 1, unit="句")
        form.spin("merge_below_chars", "短句并条上限", 0, 200, 10, unit="字")
        form.spin("chunk_limit", "单条字符上限", 20, 144, 4, unit="字")
        form.spin("page_max", "翻页上限", 1, 40, 1, unit="页")
        short = form.spin("min_interval_s", None, 0.5, 30, 0.5, width=96, unit="秒")
        full = form.spin("page_hold_s", None, 3, 30, 0.5, width=96, unit="秒")
        form.add_row("气泡停留（短条 → 满页）",
                     hbox(short, QLabel("→"), full, -1))
        self.body.addWidget(card)

        # ---- 语音输入法 ----
        card = Card("语音输入法", parent=self)
        form = self._form(card)
        self.dictation_form = form

        def tell(key: str):
            return lambda _v: ctx.settings_changed.emit(key)    # 悬浮条齿轮里的同一项跟着变

        self.anchors["dictation"] = form.check(
            "dictation_paste", "边说边粘贴到当前窗口（当语音输入法用）",
            on_change=tell("dictation_paste"), tip=PASTE_TIP)
        ensure_controllers(ctx)
        self.dictation_key = HotkeyField(ctx, "dictation_hotkey", card)
        form.add_row("开关它的热键", self.dictation_key)
        form.check("dictation_same_window", "说到一半切了窗口，等切回来再接着贴",
                   on_change=tell("dictation_same_window"), tip=SAME_WINDOW_TIP)
        form.check("dictation_autostop", "很久没说话就自动停止录音",
                   on_change=tell("dictation_autostop"), tip=AUTOSTOP_TIP)
        start = form.grid.count()
        self.stop_picker = StopPicker(ctx, card)
        form.add_row("安静多久就停", self.stop_picker, stretch=False)
        self.autostop_rows = form.widgets_since(start)
        self.body.addWidget(card)

        # ---- 剪贴板 ----
        card = Card("剪贴板", parent=self)
        form = self._form(card)
        form.check("clipboard_enabled", "同时写入系统剪贴板")
        form.combo("clipboard_mode", "剪贴板内容",
                   [(key, CLIP_MODE_LABELS[key]) for key in ("translation", "source", "both")],
                   width=220)
        self.paste_form = form
        form.check("clipboard_auto_paste", "自动粘贴到当前前台窗口（Ctrl+V）")
        form.combo("clipboard_paste_when", "粘贴时机",
                   [(key, PASTE_WHEN_LABELS[key]) for key in ("session", "each")], width=220)
        form.spin("clipboard_paste_delay_ms", "粘贴前延迟", 0, 5000, 50, unit="ms")
        form.hint("自动粘贴会向前台窗口发 Ctrl+V；焦点在游戏里时小心它把键吞掉，默认关闭。")
        self.body.addWidget(card)

        # ---- 播放设备 ----
        card = Card("声音输出", parent=self)
        form = self._form(card)
        self.output_device = output_combo(ctx, card)
        form.add_row("播放设备", self.output_device)
        form.hint("试听麦克风、回放录音、监听朗读都用它；和扬声器通道监听哪个设备互不影响。")
        self.body.addWidget(card)
        self._build_relay()

        # ---- 底部悬浮条：「看着不满意随手改」的一组，向导最后一步也指着这里 ----
        card = Card("底部悬浮条", parent=self)
        self.overlay_card = card
        form = self._form(card)
        self.overlay_switch = form.check("overlay_enabled", "显示底部悬浮条（鼠标穿透）",
                                         on_change=tell("overlay_enabled"))
        self.anchors["overlay"] = self.overlay_switch
        form.combo("overlay_size", "悬浮条尺寸",
                   [(key, OVERLAY_SIZE_LABELS[key]) for key in ("small", "medium", "large")],
                   width=220)
        form.combo("overlay_theme", "悬浮条主题",
                   [(key, OVERLAY_THEME_LABELS[key]) for key in ("auto", "dark", "light")],
                   width=220)
        opacity = form.spin("overlay_opacity", None, 0.3, 1.0, 0.02, width=80)
        gap = form.spin("overlay_gap", None, 0, 400, 8, width=80)
        self.overlay_tweak = form.add_row(
            "透明度 / 底部间距", hbox(opacity, 8, QLabel(tr("距底 px")), gap, -1))
        form.check("overlay_history", "胶囊上方显示我最近说的几句")
        count = form.spin("overlay_history_count", None, 1, 5, width=96, unit="句")
        seconds = form.spin("overlay_history_s", None, 3, 60, 1, width=96, decimals=0,
                            unit="秒")
        form.add_row("最近几句：句数 / 停留秒数",
                     hbox(count, 16, seconds, -1))
        self.body.addWidget(card)

        form.check("overlay_autohide", "很久没有新的文字就收起悬浮条",
                   on_change=lambda _on: self._show_dependent())
        start = form.grid.count()
        form.spin("overlay_autohide_s", "多久没有新文字就收起", 5, 3600, 5, unit="秒")
        self.autohide_rows = form.widgets_since(start)
        form.hint("录音中也会收起；说出新的话，或者重新开始录音，它马上回来。")

        self.api_card = LocalApiCard(ctx, self)
        self.forms.append(self.api_card.form)
        self.body.addWidget(self.api_card)
        self.body.addStretch(1)
        ctx.scene_applied.connect(self._show_dependent)
        ctx.settings_changed.connect(self._on_setting)
        self._show_dependent()

    def _form(self, card: Card) -> FormBuilder:
        form = FormBuilder(self.ctx, card.grid, card)
        self.forms.append(form)
        return form

    def _on_setting(self, key: str) -> None:
        if key.startswith("dictation_"):
            self._show_dependent()

    def _show_dependent(self, *_args: object) -> None:
        """跟着开关走的那几行：开了才显示；边说边粘时，整段粘贴停用。"""
        s = self.ctx.settings
        for widget in self.autohide_rows:
            widget.setVisible(bool(s.overlay_autohide))
        for key in ("dictation_autostop", "dictation_same_window"):
            self.dictation_form.widgets[key].setEnabled(s.dictation_paste)
        for widget in self.autostop_rows:
            widget.setVisible(s.dictation_paste and s.dictation_autostop)
        self.stop_picker.reload()
        for key in ("clipboard_auto_paste", "clipboard_paste_when"):
            self.paste_form.widgets[key].setEnabled(not s.dictation_paste)

    # ---------- 译文格式 ----------
    def _on_format(self, key: str) -> None:
        s = self.ctx.settings
        if key == "custom":
            if s.bubble_custom:
                self._apply_template(s.bubble_custom)
            else:                               # 还没写过：让他直接在框里改
                self.template_edit.setFocus()
            return
        self._use_preset(key, self._separator(), s.bubble_reading_separator)

    def _on_separator(self, key: str) -> None:
        s = self.ctx.settings
        separator = next((sep for k, _label, sep in SEPARATORS if k == key),
                         s.bubble_custom_sep)              # 上次在框里写过的符号
        self._use_preset(bubble_layout.content_of(s), separator, s.bubble_reading_separator)
        if key == "custom":
            self.template_edit.setFocus()                  # 要换符号就在框里改

    def _on_reading_separator(self, key: str) -> None:
        s = self.ctx.settings
        separator = next((sep for k, _label, sep in SEPARATORS if k == key),
                         s.bubble_custom_reading_sep)
        self._use_preset(bubble_layout.content_of(s), self._separator(), separator)
        if key == "custom":
            self.template_edit.setFocus()

    def _separator(self) -> str:
        return getattr(self.ctx.settings, self.preview.separator_field())

    def _use_preset(self, content: str, separator: str, reading_separator: str) -> None:
        changed: dict[str, object] = {"translate_enabled": content != "original",
                                      "bubble_template": "",
                                      self.preview.separator_field(): separator,
                                      "bubble_reading_separator": reading_separator}
        if content != "original":               # 只发原文时留着原来的格式，切回来还是它
            changed["show_source"] = content != "translation"
            changed["source_first"] = content == "source_first"
        self._store(changed)

    def _store(self, changed: dict[str, object]) -> None:
        s = self.ctx.settings
        changed = {k: v for k, v in changed.items() if getattr(s, k) != v}
        for name, value in changed.items():
            setattr(s, name, value)
        if changed:
            self.ctx.schedule_save()
        for name in changed:
            self.ctx.settings_changed.emit(name)
        self._show_format()

    # ---------- 气泡模板 ----------
    def variables_menu(self) -> QMenu:
        menu = QMenu(self)
        for group, items in VARIABLES:
            sub = menu.addMenu(tr(group))
            for key, name in items:
                action = sub.addAction(f"{tr(name)}  {{{key}}}")
                action.triggered.connect(partial(self._insert_variable, key))
        return menu

    def _open_variables(self) -> None:
        menu = self.variables_menu()
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        button = self.variable_button
        menu.popup(button.mapToGlobal(QPoint(0, button.height())))   # 不用 exec：不卡住事件循环

    def _insert_variable(self, key: str, _checked: bool = False) -> None:
        self.template_edit.insertPlainText("{" + key + "}")
        self.template_edit.setFocus()
        self._on_template()

    def _on_template(self) -> None:
        typed = chunking.clean_template(self.template_edit.toPlainText())
        if not typed:                         # 写坏了：退回原来的，免得气泡发空
            self.ctx.flash(tr("至少要写一个 {translation1} 或 {original}"))
            self._show_format()
        elif typed == chunking.clean_template(self.preview.current_template()):
            self._show_format()
        elif (found := self._match(typed)) is not None:
            self._use_preset(*found)
        else:
            self._apply_template(typed)

    def _match(self, typed: str) -> tuple[str, str, str] | None:
        """框里的字是不是某个按钮组合拼得出来的。"""
        s = self.ctx.settings
        separators = [self._separator(), *(sep for _k, _label, sep in SEPARATORS),
                      s.bubble_custom_sep]
        contents = [bubble_layout.content_of(s), "both", "translation", "source_first",
                    "original"]
        gaps = [s.bubble_reading_separator, *(sep for _k, _label, sep in SEPARATORS),
                s.bubble_custom_reading_sep]
        for separator in separators:
            for gap in gaps:
                for content in contents:
                    built = self.preview.preset(content, separator, gap)
                    if chunking.clean_template(built) == typed:
                        return content, separator, gap
        return None

    def _apply_template(self, template: str) -> None:
        """手写的排法：发什么、原文在前还是在后，都照它里面写的。"""
        translates = chunking.has_translation(template)
        changed: dict[str, object] = {"translate_enabled": translates}
        if translates:
            changed["show_source"] = "{original}" in template
            if "{original}" in template:
                first = min(template.index("{" + name + "}") for name in chunking.TRANSLATED
                            if "{" + name + "}" in template)
                changed["source_first"] = template.index("{original}") < first
        changed["bubble_template"] = changed["bubble_custom"] = template
        self._store(changed)

    # ---------- 提示音 ----------
    def _build_chime(self, card: QWidget, form: FormBuilder) -> None:
        """一行：开关；开了才出现：音色、试听、音量、谁能听到，最右边是导入。"""
        self.chime_switch = ToggleSwitch(tr("气泡发出去时响一声"), card)
        help_dot = HelpDot(tr(CHIME_TIP), card)
        self.chime_box = QWidget(card)
        inner = QHBoxLayout(self.chime_box)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(10)
        self.chime_pick = Combo(self.chime_box)
        self.chime_pick.setMinimumWidth(150)
        self.chime_pick.currentIndexChanged.connect(self._on_chime_pick)
        test = QPushButton(tr("试听"), self.chime_box)
        test.clicked.connect(lambda: self.ctx.engine.chime.play() if self.ctx.engine else None)
        self.chime_volume = VolumeButton(self.ctx.settings.send_sound_volume, self.chime_box)
        self.chime_volume.changed.connect(self._on_chime_volume)
        self.chime_route = SegmentRow([("self", tr("仅自己")), ("cable", tr("自己 + VB-CABLE"))],
                                      self.chime_box)
        self.chime_route.setMaximumWidth(260)
        self.chime_route.picked.connect(self._on_chime_route)
        pick = QPushButton(tr("导入音频…"), self.chime_box)
        pick.clicked.connect(self._import_chime)
        for widget in (self.chime_pick, test, self.chime_volume, self.chime_route):
            inner.addWidget(widget)
        inner.addStretch(1)
        inner.addWidget(pick)
        holder = QWidget(card)
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self.chime_switch.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        row.addWidget(self.chime_switch)
        row.addWidget(help_dot)
        row.addWidget(self.chime_box, 1)
        row.addStretch(1)                       # 收起时把多出来的空地让给这里，问号贴着开关
        form.add_full(holder)
        self.chime_switch.toggled.connect(self._on_chime_switch)
        self._show_chime()

    def _put(self, name: str, value: object) -> None:
        if getattr(self.ctx.settings, name) == value:
            return
        setattr(self.ctx.settings, name, value)
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit(name)

    def _show_chime(self) -> None:
        s = self.ctx.settings
        self.chime_switch.blockSignals(True)
        self.chime_switch.setChecked(s.send_sound)
        self.chime_switch.blockSignals(False)
        self.chime_box.setVisible(s.send_sound)           # 开关关着时，只看得见开关本身
        self.chime_pick.blockSignals(True)
        self.chime_pick.clear()
        self.chime_pick.addItem(tr("内置「啵」"), "")
        files = chime.imported()
        if s.send_sound_file and s.send_sound_file not in files:
            files.append(s.send_sound_file)    # 文件被手动删了：照样列出来，放不出会退回内置
        for name in files:
            self.chime_pick.addItem(chime.label_of(name), name)
        self.chime_pick.setCurrentIndex(max(0, self.chime_pick.findData(s.send_sound_file)))
        self.chime_pick.blockSignals(False)
        self.chime_volume.slider.blockSignals(True)
        self.chime_volume.slider.setValue(round(s.send_sound_volume * 100))
        self.chime_volume.slider.blockSignals(False)
        self.chime_route.select("cable" if s.send_sound_cable else "self")

    def _on_chime_switch(self, on: bool) -> None:
        self._put("send_sound", bool(on))
        self.chime_box.setVisible(bool(on))

    def _on_chime_pick(self, index: int) -> None:
        if index >= 0:
            self._put("send_sound_file", str(self.chime_pick.itemData(index) or ""))
            if self.ctx.engine is not None:
                self.ctx.engine.chime.play()

    def _on_chime_volume(self, value: float) -> None:
        self._put("send_sound_volume", round(value, 2))

    def _on_chime_route(self, key: str) -> None:
        if key == "cable" and not ensure_cable(self.ctx):
            self.chime_route.select("self")             # 没装：退回「仅自己」，下面弹提示
            return
        self._put("send_sound_cable", key == "cable")

    def _import_chime(self) -> None:
        patterns = " ".join(f"*{ext}" for ext in soundpad.EXTENSIONS)
        path, _ = QFileDialog.getOpenFileName(
            self, tr("选择提示音"), "", f"{tr('音频')} ({patterns})")
        if not path:
            return
        try:
            name = chime.import_file(path)
        except ValueError as exc:
            self.ctx.flash(str(exc))
            return
        self._put("send_sound_file", name)
        self._show_chime()
        if self.ctx.engine is not None:
            self.ctx.engine.chime.play()

    def _show_format(self) -> None:
        custom = self.ctx.settings.bubble_template
        self.preview.set_custom(custom)
        s = self.ctx.settings
        content = "custom" if custom else bubble_layout.content_of(s)
        self._show_buttons(content, self._separator(), s.bubble_reading_separator)
        shown = self.preview.current_template().replace("\\n", "\n")
        if self.template_edit.toPlainText() != shown:     # 一样就别重写：光标会跳回开头
            self.template_edit.setPlainText(shown)

    def _on_typing(self) -> None:
        """还在打字：按钮和预览跟着变，离开输入框才存。"""
        typed = chunking.clean_template(self.template_edit.toPlainText())
        if typed == chunking.clean_template(self.preview.current_template()):
            return
        found = self._match(typed)
        self._show_buttons(*(found or ("custom", "", "")))
        self.preview.show_template(typed)

    def _show_buttons(self, content: str, separator: str, reading_separator: str) -> None:
        self.format_row.select(content)
        for row, value in ((self.separator_row, separator),
                           (self.reading_row, reading_separator)):
            chosen = next((k for k, _label, sep in SEPARATORS if sep == value), "custom")
            row.select("custom" if content == "custom" else chosen)
        s = self.ctx.settings                    # 一个读音开关都没开：没有什么可隔的
        self.reading_row.setEnabled(content != "custom" and bool(
            s.pinyin_enabled or s.ja_bubble_enabled
            or s.pinyin_source_enabled or s.ja_bubble_source_enabled))

    def on_shown(self) -> None:
        self.preview.follow_settings()                      # 语言、注音开关改了，预览跟上
        self._show_format()
        fill_output_combo(self.ctx, self.output_device)     # 插拔过设备也跟上
        self._show_chime()
        self._fill_relay()                                  # 新开的软件也出现在列表里

    def _open_osc_guide(self) -> None:
        host = self.ctx.host
        if host is not None:
            from ..dialogs.osc_guide import show_osc_guide

            show_osc_guide(host)

    # ---------- 软件声音送进 VB-CABLE（放在「声音输出」下面） ----------
    def _build_relay(self) -> None:
        card = Card("软件声音送进 VB-CABLE", parent=self)
        self.relay_card = card
        form = self._form(card)
        form.hint("让别人在 VRChat 里听到这个软件放的声音（比如网易云）：把 VRChat 的麦克风设成 "
                  "CABLE Output，下面给软件选「同时送进 CABLE」。软件本来的声音还从耳机里响。")
        self.relay_box = QWidget(card)
        self._relay_signature: tuple | None = None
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

    def _relay_refresh(self) -> None:
        """把下拉框按设置重画一遍（在下拉框自己的信号里不能当场销毁它，晚一拍）。"""
        self._relay_signature = None
        QTimer.singleShot(0, self._fill_relay)

    def _fill_relay(self) -> None:
        chosen = list(self.ctx.settings.relay_apps)
        titles = dict(audio_process.list_window_apps())
        signature = (tuple(sorted(titles)), tuple(sorted(x.lower() for x in chosen)))
        if signature == getattr(self, "_relay_signature", None):
            return                                      # 没变化：别把下拉框销毁了重建
        self._relay_signature = signature
        while self.relay_rows.count():
            item = self.relay_rows.takeAt(0)
            gone = item.widget() if item is not None else None
            if gone is not None:
                gone.hide()
                gone.deleteLater()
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
        if on and not ensure_cable(self.ctx):
            self._relay_refresh()                       # 没装：下拉退回「只走耳机」
            return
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
