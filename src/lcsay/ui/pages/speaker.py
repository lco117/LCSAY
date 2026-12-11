"""扬声器通道页：识别别人说的话、认出是谁，以及显示它的固定窗口。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Slot
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QFileDialog, QLabel, QPushButton, QWidget

from ... import audio_process
from ...i18n import tr
from ...pin_model import PinStyle, default_size
from ...ui_common import OVERLAY_THEME_LABELS
from ..context import AppContext
from ..controllers import ensure_controllers
from ..forms import Card, FormBuilder, hbox, lang_options
from ..widgets.controls import Combo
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
        self.body.addWidget(RecordBadge(ctx, self))
        self._build_speaker()
        self.speaker_id = SpeakerIdCard(ctx, self)
        self.body.addWidget(self.speaker_id)
        self.body.addWidget(self.speaker_id.model_card)
        self.body.addWidget(self.speaker_id.room_card)
        self._build_window()
        self.body.addStretch(1)
        self.speaker.listening_changed.connect(self._on_listening)
        device_scan(ctx).changed.connect(self._show_default_output)
        ctx.settings_changed.connect(self._on_setting)
        self._fill_sources()
        self._show_default_output()

    # ---------- 识别 ----------
    def _build_speaker(self) -> None:
        card = Card("扬声器通道（别人说的话）",
                    "识别电脑正在播放的声音，只显示在扬声器字幕里，不进 VRChat 气泡。", more='采集电脑正在播放的声音（游戏对白、别人在语音里说的话），识别结果只显示在扬声器字幕（或聊天窗口）里，不进 VRChat 气泡。它跟着系统默认播放设备走，不需要装虚拟声卡。这条通道和麦克风走**同一套**实时字幕配置（重识别间隔、单句窗口、定稿静音三处设置共用），字幕只显示已经确定的部分，一句定稿就送进翻译，同时继续听下一句；关掉「语音识别」页的「实时字幕」会退回整段识别。',  # noqa: E501
                    parent=self)
        self.speaker_card = card
        form = FormBuilder(self.ctx, card.grid, card)
        self.speaker_switch = form.check("speaker_enabled", "启用扬声器识别",
                                         on_change=lambda on: self.speaker.set_enabled(bool(on)))
        form.check("speaker_partial_translate", "边听边翻：对方话没说完先出译文",
                   on_change=lambda _on: self.speaker.restart())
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
        target = form.combo("speaker_target_lang", None, lang_options(False), translate=False,
                            width=150, search=True)
        form.add_row("源语言 → 目标语言", hbox(source, QLabel("→"), target, -1))
        form.spin("speaker_vad_silence_ms", "句界静音", 200, 2000, 50, unit="ms")
        form.check("speaker_use_vad", "按人声断句（多人说话、有背景音乐时更准）")
        form.hint("热键在「通用与关于」页改；跟随系统默认播放设备。",
                  more='触发热键在「通用与关于」页配置。采集走 WASAPI 回环，跟随系统默认播放设备，所以不提供驱动选择：拔耳机或换默认设备时自动换到新设备。源语言选「自动」由识别模型判断对方说的是什么语言，目标语言才是翻成什么语言（通常与麦克风相反）。')  # noqa: E501
        self.body.addWidget(card)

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
        if key in ("speaker_view", "subtitle_background", "subtitle_image"):
            self._show_view_rows()
        if key == "speaker_preview":
            self._show_preview_button()
        if key == "speaker_process":
            self._fill_sources()

    # ---------- 固定窗口 ----------
    def _build_window(self) -> None:
        card = Card("固定窗口", parent=self)
        self.window_card = card
        form = FormBuilder(self.ctx, card.grid, card)
        self.window_form = form
        form.check("speaker_pin", "显示窗口（可拖到任意位置，下次打开回到原位）",
                   on_change=lambda _on: self.ctx.settings_changed.emit("speaker_pin"))
        form.combo("speaker_view", "显示样式",
                   [("subtitle", "屏幕字幕（像游戏里的对白）"), ("window", "聊天窗口")], width=240,
                   on_change=lambda _v: self.ctx.settings_changed.emit("speaker_view"))
        self.preview_btn = QPushButton(card)
        self.preview_btn.setCheckable(True)
        self.preview_btn.toggled.connect(self.ctx.set_speaker_preview)
        form.add_row("样式预览", self.preview_btn, stretch=False)
        self._show_preview_button()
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
        start = card.grid.count()

        def changed(key: str):
            return lambda _v: self.ctx.settings_changed.emit(key)

        def group(*keys: str) -> list[QWidget]:
            """这几项的控件和行首标签（按背景种类一起显隐）。"""
            found: list[QWidget] = []
            for key in keys:
                widget = form.widgets[key]
                row = next(r for r in range(card.grid.rowCount())
                           if (item := card.grid.itemAtPosition(r, 1)) is not None
                           and item.widget() is widget)
                label = card.grid.itemAtPosition(row, 0)
                head = label.widget() if label is not None else None
                assert head is not None
                found += [head, widget]
            return found

        form.spin("subtitle_lines", "同时显示几句", 1, 15, 1, on_change=changed("subtitle_lines"))
        form.spin("subtitle_hold_s", "每句停留", 2.0, 60.0, 1.0, unit="秒",
                  on_change=changed("subtitle_hold_s"))
        form.hint("从译文出来开始算，长句子多停一会儿；上一句没消失，下一句不会先消失。")
        form.check("subtitle_show_source", "同时显示原文",
                   on_change=changed("subtitle_show_source"))
        form.check("subtitle_show_time", "显示时间", on_change=changed("subtitle_show_time"))
        families = [("", tr("默认字体"))] + [(f, f) for f in QFontDatabase.families()]
        form.combo("subtitle_font_family", "字体", families, translate=False, width=240,
                   search=True, on_change=changed("subtitle_font_family"))
        form.spin("subtitle_font_size", "字幕字号", 14, 72, 2, unit="px",
                  on_change=changed("subtitle_font_size"))
        form.color("subtitle_text_color", "译文颜色", on_change=changed("subtitle_text_color"))
        form.color("subtitle_source_color", "原文和时间颜色",
                   on_change=changed("subtitle_source_color"))
        form.color("subtitle_outline_color", "描边颜色",
                   on_change=changed("subtitle_outline_color"))
        form.spin("subtitle_outline", "描边粗细", 0, 12, 1, unit="px",
                  on_change=changed("subtitle_outline"))
        form.combo("subtitle_background", "字幕背景",
                   [("box", "纯色"), ("image", "图片"), ("clear", "不要背景")], width=240,
                   on_change=changed("subtitle_background"))
        form.color("subtitle_bg_color", "背景颜色", on_change=changed("subtitle_bg_color"))
        self.image_name = QLabel("", card)
        choose = QPushButton(tr("选择图片…"), card)
        choose.clicked.connect(self._choose_image)
        image_label_index = card.grid.count()
        image_row = QWidget(card)
        image_row.setLayout(hbox(self.image_name, choose, -1))
        form.add_row("背景图片", image_row)
        self._image_widgets = form.widgets_since(image_label_index)
        form.transparency("subtitle_bg_opacity", "背景透明度",
                          on_change=changed("subtitle_bg_opacity"))
        form.spin("subtitle_radius", "背景圆角", 0, 40, 2, unit="px",
                  on_change=changed("subtitle_radius"))
        self._color_widgets = group("subtitle_bg_color")
        self._back_widgets = group("subtitle_bg_opacity", "subtitle_radius")
        form.combo("subtitle_align", "对齐", [("center", "居中"), ("left", "靠左")], width=240,
                   on_change=changed("subtitle_align"))
        form.spin("subtitle_width", "最宽占屏幕", 25, 95, 5, unit="%",
                  on_change=changed("subtitle_width"))
        form.check("subtitle_locked", "锁定位置（锁定后鼠标点不到字幕；关掉就能拖）",
                   on_change=changed("subtitle_locked"))
        reset = QPushButton(tr("回到默认位置"), card)
        reset.setProperty("kind", "ghost")
        reset.clicked.connect(lambda _c=False: self._reset_subtitle())
        holder = QWidget(card)
        holder.setLayout(hbox(reset, -1))
        form.add_full(holder)
        form.hint("独占全屏的游戏会盖住字幕，把游戏改成无边框窗口。VR 里在「VR 头显」页选显示位置，选「跟着头」就固定在视野中下方。")  # noqa: E501
        self.subtitle_rows = form.widgets_since(start)

    def _show_view_rows(self) -> None:
        s = self.ctx.settings
        subtitle = s.speaker_view == "subtitle"
        for widget in self.subtitle_rows:
            widget.setVisible(subtitle)
        for widget in self.window_rows:
            widget.setVisible(not subtitle)
        if subtitle:
            for widgets, show in ((self._color_widgets, s.subtitle_background == "box"),
                                  (self._image_widgets, s.subtitle_background == "image"),
                                  (self._back_widgets, s.subtitle_background != "clear")):
                for widget in widgets:
                    widget.setVisible(show)
        path = s.subtitle_image
        self.image_name.setText(Path(path).name if path else tr("还没选"))
        self.image_name.setToolTip(path)

    def _choose_image(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self, tr("选择背景图片"), self.ctx.settings.subtitle_image,
            tr("图片") + " (*.png *.jpg *.jpeg *.bmp *.webp)")
        if path:
            self.ctx.settings.subtitle_image = path
            self.ctx.schedule_save()
            self.ctx.settings_changed.emit("subtitle_image")

    def _show_preview_button(self) -> None:
        on = self.ctx.speaker_preview
        self.preview_btn.blockSignals(True)
        self.preview_btn.setChecked(on)
        self.preview_btn.blockSignals(False)
        self.preview_btn.setText(tr("结束预览") if on else tr("预览"))

    def hideEvent(self, event) -> None:
        self.ctx.set_speaker_preview(False)     # 离开这一页就结束预览
        super().hideEvent(event)

    def _reset_subtitle(self) -> None:
        if self.ctx.subtitle is not None:
            self.ctx.subtitle.reset_position()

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
        s.speaker_pin_history_limit = fresh.history_limit
        s.speaker_pin_width = width
        s.speaker_pin_height = height
        self.window_form.reload()
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("speaker_pin_width")   # 开着的窗口立刻跟着变
        self.ctx.flash(tr("扬声器窗口已恢复默认样式与尺寸"))
