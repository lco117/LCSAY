"""发送与悬浮条页：VRChat 气泡（OSC 与翻页）、剪贴板与自动粘贴、声音输出、底部悬浮条。
"""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from ...i18n import tr
from ...ui_common import (
    CLIP_MODE_LABELS,
    OVERLAY_SIZE_LABELS,
    OVERLAY_THEME_LABELS,
    PASTE_WHEN_LABELS,
    SEP_LABELS,
    SEP_ORDER,
)
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox
from ..history.player import fill_output_combo, output_combo
from ..widgets.local_api_card import LocalApiCard
from . import Page, PageSpec


class OutputPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self.forms: list[FormBuilder] = []

        # ---- VRChat 气泡（含分页） ----
        card = Card("VRChat 气泡", parent=self)
        form = self._form(card)
        form.check("osc_enabled", "发送到 VRChat chatbox（OSC）")
        host = form.entry("osc_host", None, width=160)
        port = form.spin("osc_port", None, 1, 65535, 1, width=90)
        self.osc_guide_btn = QPushButton(tr("开启步骤"), card)
        self.osc_guide_btn.clicked.connect(self._open_osc_guide)
        form.add_row("OSC 地址 / 端口",
                     hbox(host, QLabel(":"), port, 12, self.osc_guide_btn, -1))
        form.check("play_sound", "发送时播放提示音")
        form.spin("chunk_limit", "单条字符上限", 20, 144, 4, unit="字")
        page_max = form.spin("page_max", None, 1, 40, 1, width=96, unit="页")
        dwell = form.spin("page_hold_s", None, 3, 30, 0.5, width=96, unit="秒")
        form.add_row("翻页上限 / 长条停留", hbox(page_max, dwell, -1))
        form.combo("separator", "句间分隔", [(key, SEP_LABELS[key]) for key in SEP_ORDER],
                   width=260)
        self.anchors["osc"] = card
        form.hint("VRChat 里要先打开 OSC。",
                  more='VRChat 侧要开：动作菜单（按 R）→ 选项 → OSC → 开启（英文界面叫 Action Menu → Options → OSC → Enabled）。气泡单条硬限 144 字符。')  # noqa: E501
        self.body.addWidget(card)

        # ---- 剪贴板 ----
        card = Card("剪贴板", parent=self)
        form = self._form(card)
        form.check("clipboard_enabled", "同时写入系统剪贴板")
        form.combo("clipboard_mode", "剪贴板内容",
                   [(key, CLIP_MODE_LABELS[key]) for key in ("translation", "source", "both")],
                   width=220)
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

        # ---- 底部悬浮条：「看着不满意随手改」的一组，向导最后一步也指着这里 ----
        card = Card("底部悬浮条", parent=self)
        self.overlay_card = card
        form = self._form(card)
        self.overlay_switch = form.check("overlay_enabled", "显示底部悬浮条（鼠标穿透）")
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

        self.api_card = LocalApiCard(ctx, self)
        self.forms.append(self.api_card.form)
        self.body.addWidget(self.api_card)
        self.body.addStretch(1)

    def _form(self, card: Card) -> FormBuilder:
        form = FormBuilder(self.ctx, card.grid, card)
        self.forms.append(form)
        return form

    def on_shown(self) -> None:
        fill_output_combo(self.ctx, self.output_device)     # 插拔过设备也跟上

    def _open_osc_guide(self) -> None:
        host = self.ctx.host
        if host is not None:
            from ..dialogs.osc_guide import show_osc_guide

            show_osc_guide(host)
