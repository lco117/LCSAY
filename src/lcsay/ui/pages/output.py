"""发送与悬浮条页：VRChat 气泡（OSC 与翻页）、剪贴板与自动粘贴、声音输出、底部悬浮条。
"""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ... import audio_process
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
from ..widgets.controls import Combo
from ..widgets.local_api_card import LocalApiCard
from ..widgets.segment_row import SegmentRow
from ..widgets.speaker_device import app_label
from . import Page, PageSpec

#: VRChat 气泡里放什么：(键, 按钮文字, 选中后下面那行例子)
FORMATS = (
    ("both", "译文 (原文)", "气泡里是：こんにちは (你好)"),
    ("translation", "只发译文", "气泡里是：こんにちは"),
    ("source_first", "原文 (译文)", "气泡里是：你好 (こんにちは)"),
    ("original", "只发原文",
     "气泡里是：你好。我说的话不翻译、不发给翻译服务，双语也不生效；扬声器通道和屏幕翻译照常翻译。"),
)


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
        self.anchors["osc"] = card
        form.hint("VRChat 里要先打开 OSC。",
                  more='VRChat 侧要开：动作菜单（按 R）→ 选项 → OSC → 开启（英文界面叫 Action Menu → Options → OSC → Enabled）。气泡单条硬限 144 字符。')  # noqa: E501
        self.body.addWidget(card)

        # ---- 发什么：一条气泡里放哪些内容 ----
        card = Card("气泡里发什么", parent=self)
        form = self._form(card)
        self.format_row = SegmentRow([(key, tr(label)) for key, label, _example in FORMATS], card)
        self.format_row.picked.connect(self._on_format)
        form.add_full(self.format_row)
        self.format_example = form.hint("")
        form.hint("剪贴板选「译文 + 原文」时，也按这里的先后顺序排。")
        form.combo("separator", "句间分隔", [(key, SEP_LABELS[key]) for key in SEP_ORDER],
                   width=260)
        form.check("play_sound", "发送时播放提示音")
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
        self._build_relay()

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

    # ---------- 译文格式 ----------
    def _on_format(self, key: str) -> None:
        s = self.ctx.settings
        changed = {"translate_enabled": key != "original"}
        if key != "original":                   # 只发原文时留着原来的格式，切回来还是它
            changed["show_source"] = key != "translation"
            changed["source_first"] = key == "source_first"
        for name, value in changed.items():
            setattr(s, name, value)
        self.ctx.schedule_save()
        for name in changed:
            self.ctx.settings_changed.emit(name)
        self._show_format()

    def _show_format(self) -> None:
        s = self.ctx.settings
        if not s.translate_enabled:
            key = "original"
        elif not s.show_source:
            key = "translation"
        else:
            key = "source_first" if s.source_first else "both"
        self.format_row.select(key)
        self.format_example.setText(tr(next(e for k, _label, e in FORMATS if k == key)))

    def on_shown(self) -> None:
        fill_output_combo(self.ctx, self.output_device)     # 插拔过设备也跟上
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
