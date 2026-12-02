"""翻译页与自定义语言"""

from __future__ import annotations

import logging
import tkinter as tk
from tkinter import ttk

from ..i18n import tr
from ..settings import (
    ENGINE_PRESETS,
    ISO_LANGS,
    LANG_LABELS,
    LOCAL_QUANTS,
    refresh_languages,
)
from ..theme import (
    BASE_FONT,
    RoundButton,
)
from .common import HELP_TIPS

log = logging.getLogger("app")


class TranslateTabMixin:
    """翻译页与自定义语言（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 翻译页 ----------
    def _build_translate(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        # 本地 / 云端 是两套互斥的端点配置：开关放在最上面，一拨连配置一起换，
        # 底下「接口地址 / 模型名 / API Key」跟着换成本地那套或云端那套。
        self._check(parent, 0, "mt_local_enabled", "使用本地翻译模型（关闭走云端端点）")

        self._field(parent, 1, "翻译引擎")
        self.engine_var = tk.StringVar()
        self.engine_var.trace_add("write", lambda *_: self._schedule_save())
        self.engine_combo = ttk.Combobox(
            parent, textvariable=self.engine_var, state="readonly", width=46,
            values=[tr(ENGINE_PRESETS[k]["label"]) for k in ENGINE_PRESETS],
        )
        self.engine_combo.grid(row=1, column=1, sticky="we", pady=3)
        self.engine_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_engine_change())

        # 云端三项：本地模式下整行收起。直接摆在这张网格里，标签列才和上面那行对齐
        # （塞进子 Frame 会自己另起一套列宽，两行输入框就会错开）。
        self._remote_rows = [
            self._labelled_entry(parent, 2, "接口地址 base_url", "base_url", 46),
            self._labelled_entry(parent, 3, "模型名", "model", 46),
            self._labelled_entry(parent, 4, "API Key", "api_key", 46, show="*"),
        ]

        # 本地模型块：整块一个 Frame，标签列宽对齐到上面那张网格
        local = ttk.Frame(parent)
        local.grid(row=5, column=0, columnspan=2, sticky="we", pady=(2, 0))
        local.columnconfigure(1, weight=1)
        self.mt_local_frame = local
        self.mt_local_body = local
        self._field(local, 0, "本地模型")
        self.mt_quant_var = tk.StringVar()
        self.mt_quant_var.trace_add("write", lambda *_: self._schedule_save())
        ttk.Combobox(local, textvariable=self.mt_quant_var, state="readonly", width=46,
                     values=[self._quant_label(key) for key in LOCAL_QUANTS]
                     ).grid(row=0, column=1, sticky="we", pady=3)
        self.mt_size_label = ttk.Label(local, text="", style="CardHint.TLabel")
        self.mt_size_label.grid(row=1, column=1, sticky="w", pady=(0, 4))
        row = ttk.Frame(local)
        row.grid(row=2, column=1, sticky="w", pady=(4, 0))
        RoundButton(row, tr("下载模型"), self._mt_local_download, self.palette,
                    kind="ghost", width=110, height=30, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left")
        # 中断：运行时和模型文件分两段下，中断在哪一段都只丢当前那一小段
        self.mt_cancel_btn = RoundButton(
            row, tr("中断"), self._mt_local_cancel, self.palette,
            kind="secondary", width=76, height=30, font=(BASE_FONT, 10),
            bg=self.palette.bg)
        self.mt_cancel_btn.pack(side="left", padx=(8, 0))
        self.mt_cancel_btn.set_enabled(False)
        RoundButton(row, tr("加载模型"), self._mt_local_load, self.palette,
                    kind="ghost", width=110, height=30, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left", padx=(8, 0))
        RoundButton(row, tr("卸载"), self._mt_local_unload, self.palette,
                    kind="ghost", width=90, height=30, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left", padx=(8, 0))
        self.mt_progress = ttk.Progressbar(local, mode="determinate", maximum=100)
        self.mt_progress.grid(row=3, column=0, columnspan=2, sticky="we", pady=(8, 2))
        self.mt_progress_text = ttk.Label(local, text="", style="CardHint.TLabel")
        self.mt_progress_text.grid(row=4, column=0, columnspan=2, sticky="w")
        self.mt_state_label = ttk.Label(local, text="", style="CardHint.TLabel")
        self.mt_state_label.grid(row=5, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.mt_warn_label = tk.Label(
            local, text=tr("注意：本地模型常驻显存，与语音识别同时使用约需 2.6 GB；"
                          "六吉字节显卡运行 VRChat 时可能不足，建议需要时再加载。"),
            fg=self.palette.danger, bg=self.palette.bg, anchor="w", justify="left",
            wraplength=760, font=(BASE_FONT, 9))
        self.mt_warn_label.grid(row=6, column=0, columnspan=2, sticky="we", pady=(8, 0))

        self._field(parent, 6, "源语言 → 目标语言")
        lang_row = ttk.Frame(parent)
        lang_row.grid(row=6, column=1, sticky="we", pady=3)
        self.source_var = tk.StringVar()
        self.target_var = tk.StringVar()
        for var in (self.source_var, self.target_var):
            var.trace_add("write", lambda *_: self._schedule_save())
        ttk.Combobox(lang_row, textvariable=self.source_var, state="readonly", width=12,
                     values=[f"{code} {tr(name)}" for code, name in LANG_LABELS.items()]
                     ).pack(side="left")
        ttk.Label(lang_row, text="→").pack(side="left", padx=6)
        self.target_combo = ttk.Combobox(
            lang_row, textvariable=self.target_var, state="readonly", width=12,
            values=[f"{code} {tr(name)}" for code, name in LANG_LABELS.items()])
        self.target_combo.pack(side="left")
        RoundButton(lang_row, tr("添加语言"), self._add_custom_language, self.palette,
                    kind="ghost", width=100, height=30, radius=8,
                    font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left", padx=(10, 0))

        self._field(parent, 7, "并发 / 并条句数")
        pair_row = ttk.Frame(parent)
        pair_row.grid(row=7, column=1, sticky="w", pady=3)
        self._spin_in(pair_row, "concurrency", 1, 4, 1)
        self._spin_in(pair_row, "batch_sentences", 1, 5, 1)
        # 「前文句数」光看名字猜不出 0/1/2 各是什么效果，挂个问号说清楚
        ttk.Label(pair_row, text="前文句数").pack(side="left", padx=(10, 0))
        self._help_dot(pair_row, HELP_TIPS["前文句数"]).pack(side="left", padx=(4, 4))
        self._spin_in(pair_row, "context_sentences", 0, 3, 1)

        self._field(parent, 8, "短句并条上限字数")
        self._spin(parent, 8, "merge_below_chars", 0, 200, 10)
        self._field(parent, 9, "单条最短停留秒")
        self._spin(parent, 9, "min_interval_s", 0.5, 30, 0.5)
        self._field(parent, 10, "请求超时秒")
        self._spin(parent, 10, "timeout_s", 2, 60, 1)
        self._check(parent, 11, "show_source", "译文后面带上原文（译文 (原文)）")
        self._field(parent, 12, "自定义系统提示词（留空用内置）", sticky="nw")
        self.prompt_text = tk.Text(parent, height=3, wrap="word", relief="flat", bd=0,
                                   highlightthickness=1,
                                   highlightbackground=self.palette.border,
                                   font=(BASE_FONT, 11), padx=8, pady=6,
                                   bg=self.palette.surface, fg=self.palette.text,
                                   insertbackground=self.palette.text)
        self.prompt_text.grid(row=12, column=1, sticky="we", pady=3)
        self.prompt_text.bind("<FocusOut>", lambda _e: self._schedule_save())
        self._hint(parent, 13, "Index-Translate 是免费公开端点、不校验 Key；换成自己的网关时改 "
                              "base_url/model 即可。本地模型那套地址/模型名由开关自动切换。")

        # 对齐：本地那块是独立容器，把它的标签列宽对齐到上面这张网格的标签列。
        # 用 grid_bbox 而不是 winfo_reqwidth：标签格的 padx 也算进去了，差 10 px
        # 就会看出一整列控件错位。
        try:
            parent.update_idletasks()
            widest = 0
            for row in range(14):
                bbox = parent.grid_bbox(column=0, row=row)
                if bbox and bbox[2]:
                    widest = max(widest, bbox[2])
            if widest:
                local.columnconfigure(0, minsize=widest)
        except Exception:                       # noqa: BLE001
            pass
        self._refresh_mt_local_labels()
        self._apply_local_visibility()

    def _pending_iso_langs(self) -> list[tuple[str, str, str]]:
        """还没进语言下拉框的 ISO 语种（内置的、已经加过的都排除）。"""
        taken = {str(code).lower() for code in LANG_LABELS}
        return [(code, en, cn) for code, en, cn in ISO_LANGS
                if code.lower() not in taken]

    def _add_custom_language(self) -> None:
        """添加语言：从 ISO 639-1 全表里**下拉选**，不用自己敲代码和名字。

        内置表只列了翻译端点见过的语种；语言有 180 多种，让用户手打代码既容易写错，
        也记不住。所以这里直接把全表摆成一个下拉框，选完就加进语言表 ——
        加完重建一次界面，「源语言 / 目标语言」两个下拉框里立刻能选到。
        """
        pending = self._pending_iso_langs()
        if not pending:
            self.status_label.configure(text=tr("内置列表已经包含全部 ISO 语言"))
            return
        palette = self.palette
        labels = [f"{code} · {(cn or en)}" for code, en, cn in pending]
        picked = {"index": -1}
        selected = {"combo": None}
        settled = {"done": False}

        def finish(ok: bool) -> None:
            if settled["done"]:
                return
            settled["done"] = True
            combo = selected["combo"]
            if ok and combo is not None and combo.current() >= 0:
                picked["index"] = combo.current()
            self.host.close(notify=False)
            if 0 <= picked["index"] < len(pending):
                self._commit_custom_language(pending[picked["index"]])

        def build(card: tk.Frame) -> None:
            tk.Label(card, text=tr("添加语言"), bg=palette.surface, fg=palette.text,
                     font=(BASE_FONT, 13, "bold"), anchor="w").pack(
                fill="x", padx=24, pady=(20, 8))
            tk.Label(card,
                     text=tr("从 ISO 639-1 全表里选一门语言，选完它就会出现在上面两个语言下拉框里。"),  # noqa: E501
                     bg=palette.surface, fg=palette.text, font=(BASE_FONT, 10),
                     justify="left", wraplength=460, anchor="w").pack(
                fill="x", padx=24)
            form = tk.Frame(card, bg=palette.surface)
            form.pack(fill="x", padx=24, pady=(14, 0))
            combo = ttk.Combobox(form, values=labels, state="readonly", width=38)
            combo.current(0)
            combo.pack(fill="x")
            selected["combo"] = combo
            buttons = tk.Frame(card, bg=palette.surface)
            buttons.pack(fill="x", padx=24, pady=(18, 18))
            RoundButton(buttons, tr("确定"), lambda: finish(True), palette,
                        kind="primary", width=112, height=34,
                        font=(BASE_FONT, 10, "bold"),
                        bg=palette.surface).pack(side="right")
            RoundButton(buttons, tr("取消"), lambda: finish(False), palette,
                        kind="ghost", width=96, height=34, font=(BASE_FONT, 10),
                        bg=palette.surface).pack(side="right", padx=(0, 8))

        # 异步：选完在 finish 里继续，不阻塞事件循环（阻塞会释放 GIL，
        # 窗口过程一回调就 Fatal Python error，见 _choice_dialog 的说明）
        self.host.show(build, width=520, anchor="center", dim=True,
                       escape=lambda: finish(False), enter=lambda: finish(True))

    def _commit_custom_language(self, entry: tuple[str, str, str]) -> None:
        """把选中的 ISO 语种写进 custom_langs，并重建界面让下拉立刻能选到。"""
        code, english, chinese = entry
        lines = [ln.strip() for ln in (self.settings.custom_langs or "").splitlines()
                 if ln.strip()]
        lines = [ln for ln in lines
                 if ln.partition("=")[0].strip().lower() != code.lower()]
        lines.append(f"{code}={english}")
        self.settings.custom_langs = chr(10).join(lines)
        refresh_languages(self.settings.custom_langs)
        self.status_label.configure(text=tr("已添加语言：{name}",
                                            name=(chinese or english)))
        self._apply_theme(self.settings.theme, force=True)   # 下拉里立刻能选

    def _labelled_entry(self, parent, row: int, text: str, key: str, width: int = 30,
                        show: str | None = None):
        """一行「标签 + 输入框」，返回两个控件：整行要隐藏时两个都得收。"""
        label = self._field(parent, row, text)
        widget = self._entry(parent, row, key, width, show)
        return label, widget

    def _spin_in(self, parent, key: str, low, high, inc=1.0, width: int = 6):
        kind = "int" if isinstance(getattr(self.settings, key), int) else "str"
        var = self._var(key, "int") if kind == "int" else self._var(key)
        widget = ttk.Spinbox(parent, from_=low, to=high, increment=inc, width=width,
                             textvariable=var)
        widget.pack(side="left")
        self.widgets[key] = widget
        return widget
