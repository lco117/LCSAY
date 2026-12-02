"""识别、输出、关于三个设置页的构建"""

from __future__ import annotations

import logging
import tkinter as tk
import webbrowser
from tkinter import ttk

from .. import __version__
from ..i18n import LANGUAGES as UI_LANGUAGES
from ..i18n import tr
from ..paths import data_dir, logs_dir
from ..theme import (
    BASE_FONT,
    RoundButton,
    palette_for,
)
from .common import (
    BACKEND_LABELS,
    CLIP_MODE_LABELS,
    HOTKEY_ROWS,
    OVERLAY_SIZE_LABELS,
    OVERLAY_THEME_LABELS,
    PASTE_WHEN_LABELS,
    SEP_LABELS,
    SEP_ORDER,
)

log = logging.getLogger("app")


class SettingsPagesMixin:
    """识别、输出、关于三个设置页的构建（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 识别页 ----------
    def _build_asr(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        # 驱动（host API）单独一栏：同一支麦克风在 MME / DirectSound / WASAPI /
        # WDM-KS 下会各出现一次，全塞一个下拉里会变成几十项还重名。
        self._field(parent, 0, "驱动")
        self.host_var = tk.StringVar()
        self.host_combo = ttk.Combobox(parent, textvariable=self.host_var,
                                       state="readonly", width=40)
        self.host_combo.grid(row=0, column=1, sticky="we", pady=3)
        self.host_var.trace_add("write", lambda *_: self._on_host_change())

        self._field(parent, 1, "麦克风")
        self.device_combo = ttk.Combobox(parent, state="readonly", width=40)
        self.device_combo.grid(row=1, column=1, sticky="we", pady=3)
        self.device_combo.bind("<<ComboboxSelected>>", lambda _e: self._schedule_save())
        ttk.Button(parent, text="刷新", command=self._refresh_devices).grid(
            row=1, column=2, padx=(6, 0))

        self._field(parent, 2, "说话方式")
        self.mode_var = tk.StringVar()
        self.mode_var.trace_add("write", lambda *_: self._schedule_save())
        self.mode_combo = ttk.Combobox(
            parent, textvariable=self.mode_var, state="readonly", width=40,
            values=[tr("按住/按一下热键定界（ptt）"),
                    tr("常开连续监听，VAD 自动切句（vad）")])
        self.mode_combo.grid(row=2, column=1, sticky="we", pady=3)

        self._field(parent, 3, "识别后端")
        self.backend_var = tk.StringVar()
        self.backend_var.trace_add("write", lambda *_: self._schedule_save())
        self.backend_combo = ttk.Combobox(
            parent, textvariable=self.backend_var, state="readonly", width=40,
            values=[tr(BACKEND_LABELS["cpu"]), tr(BACKEND_LABELS["vulkan"])])
        self.backend_combo.grid(row=3, column=1, sticky="we", pady=3)

        self._check(parent, 4, "live_caption", "实时字幕")
        self._field(parent, 5, "字幕重识别间隔 ms（0=自动）")
        self._spin(parent, 5, "caption_step_ms", 0, 3000, 100)
        self._field(parent, 6, "字幕窗口秒数")
        self._spin(parent, 6, "caption_window_s", 2, 30, 1)
        self._field(parent, 7, "字幕定稿静音 ms")
        self._spin(parent, 7, "caption_min_silence_ms", 200, 2000, 50)
        self._field(parent, 8, "静音判定 ms（连续监听）")
        self._spin(parent, 8, "vad_min_silence_ms", 200, 2000, 50)
        self._field(parent, 9, "单段上限秒")
        self._spin(parent, 9, "max_speech_s", 3, 60, 1)
        self._hint(
            parent, 10,
            "字幕是滚动重解码，和最终译文用的整段识别是两条路："
            "cpu 下会落后（自动放宽到 900 ms 一轮），vulkan 才跟得上。",
        )
        self._hint(
            parent, 11,
            "「字幕定稿静音」就是 ptt 模式下的一句边界："
            "连续静音到这么久才封句投给翻译 —— 调小出译文更快，"
            "但换气会被切断，调大更稳但句末更慢。",
        )
        self._hint(
            parent, 12,
            "连续监听：字幕只做显示，译文仍按 VAD 静音定段后整段识别，"
            "避免同一句被翻两次；最后半句在停止时也会补上。",
        )

    # ---------- STT 页：扬声器通道分区 ----------
    def _build_stt_model_section(self, parent) -> None:
        """识别模型下载的入口放在 STT 页：这里是用户真正会用到的页面。"""
        body = self._section(
            parent, "语音识别模型",
            "首次使用需要下载 Qwen3-ASR 模型（约 811 MiB，可断点续传）。"
            "下载源可在下面切换；模型只影响识别，不影响翻译。")
        self._field(body, 0, "状态")
        self.model_label = ttk.Label(body, text="…")
        self.model_label.grid(row=0, column=1, sticky="w", pady=3)
        self._field(body, 1, "下载源")
        self.mirror_var = tk.StringVar()
        self.mirror_combo = ttk.Combobox(
            body, textvariable=self.mirror_var, state="readonly", width=30)
        self.mirror_combo.grid(row=1, column=1, sticky="w", pady=3)
        row = ttk.Frame(body, style="Card.TFrame")
        row.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 2))
        self.download_btn = ttk.Button(row, text=tr("下载模型"), command=self._start_download)
        self.download_btn.pack(side="left")
        # 中断：只在真正下载时亮着。已下好的分片留在盘上，下次接着下。
        self.download_cancel_btn = RoundButton(
            row, tr("中断"), self._cancel_download, self.palette,
            kind="secondary", width=72, height=30, radius=8,
            font=(BASE_FONT, 10), bg=self.palette.surface)
        self.download_cancel_btn.pack(side="left", padx=(8, 0))
        try:
            self.download_cancel_btn.set_enabled(False)
        except Exception:                       # noqa: BLE001
            pass
        self.load_btn = RoundButton(row, tr("加载模型"), self._start_model_load, self.palette,
                                    kind="secondary", width=118, height=32,
                                    font=(BASE_FONT, 10), bg=self.palette.surface)
        self.load_btn.pack(side="left", padx=8)
        self.progress = ttk.Progressbar(body, mode="determinate", maximum=100)
        self.progress.grid(row=3, column=0, columnspan=2, sticky="we", pady=6)
        self.model_hint = ttk.Label(body, text="", style="Dim.TLabel",
                                    wraplength=760, justify="left")
        self.model_hint.grid(row=4, column=0, columnspan=2, sticky="w")

    # ---------- 输出页 ----------
    def _build_output(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        self._check(parent, 0, "osc_enabled", "发送到 VRChat chatbox（OSC）")
        self._field(parent, 1, "OSC 地址 / 端口")
        osc_row = ttk.Frame(parent)
        osc_row.grid(row=1, column=1, sticky="w", pady=3)
        ttk.Entry(osc_row, textvariable=self._var("osc_host"), width=16).pack(side="left")
        ttk.Label(osc_row, text=" : ").pack(side="left")
        ttk.Spinbox(osc_row, from_=1, to=65535, width=8,
                    textvariable=self._var("osc_port", "int")).pack(side="left")
        self.osc_guide_btn = ttk.Button(osc_row, text=tr("开启步骤"),
                                       command=self._open_osc_guide)
        self.osc_guide_btn.pack(side="left", padx=(12, 0))
        self._check(parent, 2, "play_sound", "发送时播放提示音")

        ttk.Separator(parent).grid(row=3, column=0, columnspan=2, sticky="we", pady=8)
        self._check(parent, 4, "clipboard_enabled", "同时写入系统剪贴板")
        self._field(parent, 5, "剪贴板内容")
        self.clip_mode_var = tk.StringVar()
        self.clip_mode_var.trace_add("write", lambda *_: self._on_clip_change())
        ttk.Combobox(parent, textvariable=self.clip_mode_var, state="readonly", width=22,
                     values=[tr(CLIP_MODE_LABELS[k]) for k in ("translation", "source", "both")]
                     ).grid(row=5, column=1, sticky="w", pady=3)

        self._check(parent, 6, "clipboard_auto_paste", "自动粘贴到当前前台窗口（Ctrl+V）")
        self._field(parent, 7, "粘贴时机")
        self.paste_when_var = tk.StringVar()
        self.paste_when_var.trace_add("write", lambda *_: self._on_clip_change())
        ttk.Combobox(parent, textvariable=self.paste_when_var, state="readonly", width=22,
                     values=[tr(PASTE_WHEN_LABELS[k]) for k in ("session", "each")]
                     ).grid(row=7, column=1, sticky="w", pady=3)
        self._field(parent, 8, "粘贴前延迟 ms")
        self._spin_in_row(parent, 8, "clipboard_paste_delay_ms", 0, 5000, 50, 7)

        ttk.Separator(parent).grid(row=9, column=0, columnspan=2, sticky="we", pady=8)
        self._field(parent, 10, "单条字符上限")
        self._spin(parent, 10, "chunk_limit", 20, 144, 4)
        self._field(parent, 11, "翻页上限 / 每页秒")
        page_row = ttk.Frame(parent)
        page_row.grid(row=11, column=1, sticky="w", pady=3)
        self._spin_in(page_row, "page_max", 1, 40, 1)
        self._spin_in(page_row, "page_dwell_s", 1, 30, 0.5)
        self._field(parent, 12, "句间分隔")
        self.sep_var = tk.StringVar()
        self.sep_var.trace_add("write", lambda *_: self._schedule_save())
        # 三档都要列出来：nl 一句一行 / space 空格隔开 / none 直接接在后面
        # （不分行也不空格，最省字符）。选项文案跟界面语言走，所以用 tr(SEP_LABELS)。
        self.sep_combo = ttk.Combobox(parent, textvariable=self.sep_var,
                                      state="readonly", width=24,
                                      values=[tr(SEP_LABELS[k]) for k in SEP_ORDER])
        self.sep_combo.grid(row=12, column=1, sticky="w", pady=3)

        self._hint(parent, 13, "VRChat 侧要开：Action Menu → Options → OSC → Enabled。"
                              "气泡单条硬限 144 字符。")
        self._hint(parent, 14, "自动粘贴会向前台窗口发 Ctrl+V；焦点在游戏里时小心它把键吞掉，"
                              "默认关闭。")

        # 底部悬浮条单独成组，放在整页最下面：「看着不满意随手改」的一组动作，
        # 向导最后一步也指着这里。
        ttk.Separator(parent).grid(row=15, column=0, columnspan=2, sticky="we",
                                   pady=(14, 6))
        self.overlay_heading = ttk.Label(parent, text="底部悬浮条", style="H1.TLabel")
        self.overlay_heading.grid(row=16, column=0, columnspan=2, sticky="w",
                                  pady=(0, 4))
        self.overlay_switch = self._check(parent, 17, "overlay_enabled",
                                          "显示底部悬浮条（鼠标穿透）")
        self._field(parent, 18, "悬浮条尺寸")
        self.overlay_size_var = tk.StringVar()
        self.overlay_size_var.trace_add("write", lambda *_: self._on_overlay_change())
        self.overlay_size_combo = ttk.Combobox(
            parent, textvariable=self.overlay_size_var, state="readonly", width=24,
            values=[tr(OVERLAY_SIZE_LABELS[k]) for k in ("small", "medium", "large")])
        self.overlay_size_combo.grid(row=18, column=1, sticky="w", pady=3)

        self._field(parent, 19, "悬浮条主题")
        self.overlay_theme_var = tk.StringVar()
        self.overlay_theme_var.trace_add("write", lambda *_: self._on_overlay_change())
        self.overlay_theme_combo = ttk.Combobox(
            parent, textvariable=self.overlay_theme_var, state="readonly", width=24,
            values=[tr(OVERLAY_THEME_LABELS[k]) for k in ("auto", "dark", "light")])
        self.overlay_theme_combo.grid(row=19, column=1, sticky="w", pady=3)

        self._field(parent, 20, "透明度 / 底部间距")
        tweak = ttk.Frame(parent)
        tweak.grid(row=20, column=1, sticky="w", pady=3)
        self._spin_in_row(tweak, 0, "overlay_opacity", 0.3, 1.0, 0.02, 6, column=0)
        ttk.Label(tweak, text="  距底 px").grid(row=0, column=1, sticky="w", padx=(8, 4))
        self._spin_in_row(tweak, 0, "overlay_gap", 0, 400, 8, 6, column=2)
        self.overlay_tweak = tweak

        # 页尾留白：向导卡片浮在窗口底部，最后一步要指「底部悬浮条」这一组，
        # 没有这段空白就滚不动 —— 内容已经到底，红框只能缩在卡片后面。
        ttk.Frame(parent, height=200).grid(row=21, column=0, columnspan=2)

    # ---------- 模型与关于 ----------
    def _build_about(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        # 这一页不放识别模型区：下载与加载都在「语音识别」页，这里连指路都不留
        # （整块清空，不出现任何模型下载或跳转到别的页的字样）。
        self._check(parent, 0, "auto_load_model", "启动时自动加载模型（不用等第一次按热键）")

        # ---- 热键：三个都在这里，其它页不再出现热键输入框 ----
        ttk.Label(parent, text=tr("热键"), style="CardTitle.TLabel").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(16, 2))
        ttk.Label(parent,
                  text=tr("三个热键各自独立。点「录制」按一次组合键，或者直接输；录完／改完要点「{apply}」才生效，没改动时那个按钮是灰的。留空按默认值处理。",
                          apply=tr("应用热键")),
                  style="CardHint.TLabel", wraplength=760, justify="left").grid(
            row=2, column=0, columnspan=2, sticky="w")

        self._hotkey_entries: dict[str, ttk.Entry] = {}
        self._hotkey_record_buttons: dict[str, RoundButton] = {}
        self._hotkey_status: dict[str, tk.Label] = {}
        for index, (key, label_text) in enumerate(HOTKEY_ROWS):
            row = 3 + index
            self._field(parent, row, label_text)
            holder = ttk.Frame(parent)
            holder.grid(row=row, column=1, sticky="w", pady=3)
            entry = ttk.Entry(holder, textvariable=self._var(key), width=22,
                              font=(BASE_FONT, 10))
            entry.pack(side="left")
            # 失焦时把写法归一：Alt+Shift 和 shift+alt 是同一组键，只留一种顺序
            entry.bind("<FocusOut>", lambda _e, k=key: self._normalize_hotkey_entry(k))
            button = RoundButton(
                holder, tr("录制"), lambda k=key: self._toggle_hotkey_record(k),
                self.palette, kind="secondary", width=82, height=30, radius=8,
                font=(BASE_FONT, 10), bg=self.palette.bg)
            button.pack(side="left", padx=(8, 0))
            # 这一行的注册结果就写在这一行后面：已生效 / 被 X 占用 / 待应用。
            # 用 tk.Label 而不是 ttk：ttk 的 foreground 只能走 style，改不了单行颜色。
            status = tk.Label(holder, text="", bg=self.palette.bg,
                              fg=self.palette.text_dim, font=(BASE_FONT, 9),
                              anchor="w", justify="left")
            status.pack(side="left", padx=(10, 0))
            self._hotkey_entries[key] = entry
            self._hotkey_record_buttons[key] = button
            self._hotkey_status[key] = status
            # 输入框一改就重算「有没有未应用的改动」：应用按钮跟着灰/蓝
            var = self.vars.get(key)
            if var is not None:
                var.trace_add("write", lambda *_a, k=key: self._on_hotkey_edit(k))
        # 兼容旧引用（录制按钮、输入框）
        self.hotkey_entry = self._hotkey_entries["hotkey"]
        self.hotkey_record_btn = self._hotkey_record_buttons["hotkey"]
        self.hotkey_row = self._hotkey_entries["hotkey"].master

        buttons = ttk.Frame(parent)
        buttons.grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.hotkey_apply_btn = RoundButton(
            buttons, tr("应用热键"), self._apply_hotkeys, self.palette,
            kind="primary", width=110, height=30, radius=8,
            font=(BASE_FONT, 10), bg=self.palette.bg)
        self.hotkey_apply_btn.pack(side="left")
        # 恢复默认走 secondary：有底色有边，看得出来是个按钮，不是一行灰字
        self.hotkey_reset_btn = RoundButton(
            buttons, tr("恢复默认"), self._reset_hotkeys, self.palette,
            kind="secondary", width=104, height=30, radius=8,
            font=(BASE_FONT, 10), bg=self.palette.bg)
        self.hotkey_reset_btn.pack(side="left", padx=(8, 0))
        ttk.Frame(parent, height=2).grid(row=7, column=0, columnspan=2)
        self._refresh_hotkey_dirty()

        self._field(parent, 8, "外观主题")
        self.theme_var = tk.StringVar(value=tr(self.palette.label))
        self.theme_var.trace_add("write", lambda *_: self._on_theme_pick())
        ttk.Combobox(parent, textvariable=self.theme_var, state="readonly", width=18,
                     values=[tr(p.label) for p in (palette_for("dark"), palette_for("light"))]
                     ).grid(row=8, column=1, sticky="w", pady=3)

        self._field(parent, 9, "界面语言")
        self.lang_var = tk.StringVar()
        self.lang_var.trace_add("write", lambda *_: self._on_lang_change())
        self.lang_combo = ttk.Combobox(
            parent, textvariable=self.lang_var, state="readonly", width=18,
            values=[f"{code} {name}" for code, name in UI_LANGUAGES])
        self.lang_combo.grid(row=9, column=1, sticky="w", pady=3)

        self._field(parent, 10, "日志级别")
        self.log_level_var = tk.StringVar()
        self.log_level_var.trace_add("write", lambda *_: self._schedule_save())
        ttk.Combobox(parent, textvariable=self.log_level_var, state="readonly", width=20,
                     values=["DEBUG", "INFO", "WARNING", "ERROR"]
                     ).grid(row=10, column=1, sticky="w")
        row = ttk.Frame(parent)
        row.grid(row=11, column=0, columnspan=2, sticky="w", pady=8)
        ttk.Button(row, text="打开数据目录", command=lambda: self._open(data_dir())
                   ).pack(side="left")
        ttk.Button(row, text="打开日志", command=lambda: self._open(logs_dir())
                   ).pack(side="left", padx=6)
        ttk.Button(row, text=tr("首次设置向导"),
                   command=self.start_wizard).pack(side="left", padx=6)
        ttk.Label(parent, text=f"LCSAY v{__version__} · MIT License · "
                              f"Qwen3-ASR + Index-Translate",
                  style="Dim.TLabel").grid(row=12, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Button(parent, text="检查更新", command=self._manual_update_check
                   ).grid(row=13, column=1, sticky="w", pady=6)
        # 项目主页：GitHub 的猫头。深色主题用白的、浅色主题用深灰的 ——
        # 同一张白图在浅色按钮上会糊成一片白（实测）。
        self._github_image = self._asset_image(
            "github.png" if self.palette.name != "light" else "github-dark.png")
        RoundButton(parent, "项目主页",
                    lambda: webbrowser.open("https://github.com/lco117/LCSAY"),
                    self.palette, kind="ghost", width=146, height=36, radius=9,
                    font=(BASE_FONT, 10), bg=self.palette.bg,
                    image=self._github_image).grid(row=13, column=0, sticky="w", pady=6)

        # 页尾留白：向导第 1 步要指「界面语言」那一行，卡片浮在窗口底部 ——
        # 没有这段空白，页面滚到底时下拉栏还压在卡片后面，只能把卡片翻到顶部。
        ttk.Frame(parent, height=200).grid(row=14, column=0, columnspan=2)
