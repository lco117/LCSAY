"""扬声器通道页：识别别人说的话、认出是谁，以及显示它的固定窗口。"""

from __future__ import annotations

from PySide6.QtCore import Slot
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from ...i18n import tr
from ...pin_model import PinStyle, default_size
from ...ui_common import OVERLAY_THEME_LABELS
from ..context import AppContext
from ..controllers import ensure_controllers
from ..forms import Card, FormBuilder, hbox, lang_options
from ..widgets.speaker_device import ToneButton, device_scan, speaker_combo
from ..widgets.speaker_id import SpeakerIdCard
from . import Page, PageSpec


class SpeakerPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        _models, self.speaker = ensure_controllers(ctx)
        self._build_speaker()
        self.speaker_id = SpeakerIdCard(ctx, self)
        self.body.addWidget(self.speaker_id)
        self.body.addWidget(self.speaker_id.model_card)
        self.body.addWidget(self.speaker_id.room_card)
        self._build_window()
        self.body.addStretch(1)
        self.speaker.listening_changed.connect(self._on_listening)
        device_scan(ctx).changed.connect(self._show_default_output)
        self._show_default_output()

    # ---------- 识别 ----------
    def _build_speaker(self) -> None:
        card = Card("扬声器通道（别人说的话）",
                    "识别电脑正在播放的声音，只显示在固定窗口里，不进 VRChat 气泡。", more='采集电脑正在播放的声音（游戏对白、别人在语音里说的话），识别结果只显示在屏幕左上角那个固定窗口里，不进 VRChat 气泡。它跟着系统默认播放设备走，不需要装虚拟声卡。这条通道和麦克风走**同一套**实时字幕配置（重识别间隔、单句窗口、定稿静音三处设置共用），窗口只显示已经确定的部分，一句定稿就送进翻译，同时继续听下一句；关掉「语音识别」页的「实时字幕」会退回整段识别。',  # noqa: E501
                    parent=self)
        self.speaker_card = card
        form = FormBuilder(self.ctx, card.grid, card)
        self.speaker_switch = form.check("speaker_enabled", "启用扬声器识别",
                                         on_change=lambda on: self.speaker.set_enabled(bool(on)))
        self.speaker_device_combo = speaker_combo(self.ctx, card)
        refresh = QPushButton(tr("刷新"), card)
        refresh.setProperty("kind", "ghost")
        refresh.clicked.connect(self.refresh_speaker_devices)
        self.speaker_device_label = QLabel("", card)
        self.speaker_device_label.setProperty("role", "hint")
        self.speaker_device_label.setWordWrap(True)
        device_row = hbox(self.speaker_device_combo, refresh, ToneButton(self.ctx, card))
        device_row.setStretch(0, 1)
        form.add_row("监听设备", device_row)
        form.add_row("", self.speaker_device_label)
        source = form.combo("speaker_source_lang", None, lang_options(True), translate=False,
                            width=150)
        target = form.combo("speaker_target_lang", None, lang_options(False), translate=False,
                            width=150)
        form.add_row("源语言 → 目标语言", hbox(source, QLabel("→"), target, -1))
        form.spin("speaker_vad_silence_ms", "句界静音 ms", 200, 2000, 50)
        form.check("speaker_use_vad", "按人声断句（多人说话、有背景音乐时更准）")
        form.hint("热键在「通用与关于」页改；跟随系统默认播放设备。",
                  more='触发热键在「通用与关于」页配置。采集走 WASAPI 回环，跟随系统默认播放设备，所以不提供驱动选择：拔耳机或换默认设备时自动换到新设备。源语言选「自动」由识别模型判断对方说的是什么语言，目标语言才是翻成什么语言（通常与麦克风相反）。')  # noqa: E501
        self.body.addWidget(card)

    # ---------- 固定窗口 ----------
    def _build_window(self) -> None:
        card = Card("固定窗口", parent=self)
        self.window_card = card
        form = FormBuilder(self.ctx, card.grid, card)
        self.window_form = form
        form.check("speaker_pin", "显示窗口（可拖到任意位置，下次打开回到原位）",
                   on_change=lambda _on: self.ctx.settings_changed.emit("speaker_pin"))
        form.hint("要给对方的话加拼音或日语读音，到「注音」页打开。")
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
        self.body.addWidget(card)

    def refresh_speaker_devices(self) -> None:
        device_scan(self.ctx).request(again=True)

    def on_shown(self) -> None:
        self.speaker_id.refresh()

    @Slot()
    def _show_default_output(self) -> None:
        name = device_scan(self.ctx).default_name
        self.speaker_device_label.setText(tr("默认输出：{name}").format(name=name) if name else "")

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
