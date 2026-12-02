"""热词页"""

from __future__ import annotations

import logging
import tkinter as tk
from tkinter import ttk

from ..i18n import tr
from ..settings import (
    HOTWORD_EXAMPLE,
    HOTWORD_MAX,
    HOTWORD_WARN,
    parse_hotwords,
)
from ..theme import (
    BASE_FONT,
    RoundButton,
)

log = logging.getLogger("app")


class HotwordMixin:
    """热词页（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 热词表页 ----------
    def _build_hotwords(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        # 关闭状态这一页只有开关本身（和图像识别页一个规矩）
        self._check(parent, 0, "hotword_enabled", "启用热词表")

        body = ttk.Frame(parent)
        body.grid(row=1, column=0, columnspan=2, sticky="we", pady=(6, 0))
        body.columnconfigure(1, weight=1)
        self.hotword_body = body

        self._hint(body, 0, "热词只作用于识别阶段：它决定 ASR 把你的口语听成哪个写法"
                            "（小玲 → 小绫、同古何人 → 桐谷和人），不改变翻译层怎么译。")

        self._field(body, 1, "热词表", sticky="nw")
        box = ttk.Frame(body)
        box.grid(row=1, column=1, sticky="we", pady=3)
        self.hotword_text = tk.Text(box, height=12, wrap="none", relief="flat", bd=0,
                                    highlightthickness=1,
                                    highlightbackground=self.palette.border,
                                    font=(BASE_FONT, 11), padx=8, pady=6,
                                    bg=self.palette.surface, fg=self.palette.text,
                                    insertbackground=self.palette.text)
        self.hotword_text.pack(side="left", fill="both", expand=True)
        bar = ttk.Scrollbar(box, orient="vertical", command=self.hotword_text.yview)
        bar.pack(side="right", fill="y")
        self.hotword_text.configure(yscrollcommand=bar.set)
        self.hotword_text.bind("<KeyRelease>", lambda _e: self._on_hotword_edit())
        self.hotword_text.bind("<FocusOut>", lambda _e: self._schedule_save())

        self.hotword_count = tk.Label(body, text="", anchor="w", justify="left",
                                      bg=self.palette.bg, fg=self.palette.text_dim,
                                      font=(BASE_FONT, 10))
        self.hotword_count.grid(row=2, column=0, columnspan=2, sticky="we", pady=(4, 2))
        self.hotword_state = tk.Label(body, text="", anchor="w", justify="left",
                                      bg=self.palette.bg, fg=self.palette.text_dim,
                                      font=(BASE_FONT, 10), wraplength=880)
        self.hotword_state.grid(row=3, column=0, columnspan=2, sticky="we", pady=(0, 6))

        row = ttk.Frame(body)
        row.grid(row=4, column=0, columnspan=2, sticky="w", pady=4)
        RoundButton(row, "填入示例", self._fill_hotword_example, self.palette,
                    kind="secondary", width=104, height=32,
                    font=(BASE_FONT, 10), bg=self.palette.bg).pack(side="left")
        RoundButton(row, "清空", self._clear_hotwords, self.palette, kind="ghost",
                    width=76, height=32, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left", padx=8)
        # 「保存」：默认灰着（没有改动），一改就亮成主色 —— 用户能一眼看出
        # 「我改的东西生效了没有」，比一个永远亮着的「立即生效」清楚。
        self.hotword_save_btn = RoundButton(
            row, tr("保存"), self._apply_hotwords_now, self.palette,
            kind="primary", width=104, height=32,
            font=(BASE_FONT, 10, "bold"), bg=self.palette.bg)
        self.hotword_save_btn.pack(side="left")
        self.hotword_dirty_hint = tk.Label(
            row, text="", anchor="w", bg=self.palette.bg,
            fg=self.palette.text_dim, font=(BASE_FONT, 10))
        self.hotword_dirty_hint.pack(side="left", padx=(10, 0))
        self._hotword_dirty = False
        self._set_hotword_dirty(False)

        self._hint(body, 5, "一行一个，也认逗号 / 顿号 / 分号；先写的更优先"
                            "（词表按顺序进解码上下文）。")
        self._hint(body, 6, f"建议 40~60 条以内。实测 cpu 后端每多 1 条约 +45 ms 预填充："
                            f"10 条 1.56 s、40 条 2.89 s、120 条 8.8 s（裸跑 1.43 s，4.3 s 音频）；"
                            f"vulkan 后端几乎不涨。超过 {HOTWORD_MAX} 条只取前 {HOTWORD_MAX} 条，"
                            f"单条超过 40 字会被丢掉。")
        self._hint(body, 7, "只放名词：朋友昵称、人名、游戏名、平台名。别放整句 —— "
                            "热词是偏置不是替换，放句子只会白付预填充时间。")
        self._refresh_hotword_status()
        self._apply_hotword_visibility()

    def _apply_hotword_visibility(self) -> None:
        """热词表开关关闭时，这一页只剩开关本身。"""
        body = getattr(self, "hotword_body", None)
        if body is None:
            return
        var = self.vars.get("hotword_enabled")
        enabled = bool(var.get()) if var is not None else bool(self.settings.hotword_enabled)
        try:
            body.grid() if enabled else body.grid_remove()
        except Exception:                       # noqa: BLE001
            pass
        self._scroll_to_top(getattr(self, "tab_hotword", None))

    def _set_hotword_dirty(self, dirty: bool) -> None:
        """热词表有没有没保存的改动：按钮亮/灰 + 旁边一句话。"""
        self._hotword_dirty = bool(dirty)
        button = getattr(self, "hotword_save_btn", None)
        if button is not None:
            try:
                button.set_enabled(self._hotword_dirty)
            except Exception:                   # noqa: BLE001
                pass
        hint = getattr(self, "hotword_dirty_hint", None)
        if hint is not None:
            try:
                hint.configure(text=tr("有改动，点「保存」生效") if self._hotword_dirty
                               else tr("已保存"))
            except Exception:                   # noqa: BLE001
                pass

    def _on_hotword_edit(self) -> None:
        self._refresh_hotword_status()
        self._set_hotword_dirty(True)
        self._schedule_save()

    def _hotword_terms(self) -> list[str]:
        if not hasattr(self, "hotword_text"):
            return []
        return parse_hotwords(self.hotword_text.get("1.0", "end"))

    def _fill_hotword_example(self) -> None:
        self.hotword_text.delete("1.0", "end")
        self.hotword_text.insert("1.0", HOTWORD_EXAMPLE)
        self._on_hotword_edit()

    def _clear_hotwords(self) -> None:
        self.hotword_text.delete("1.0", "end")
        self._on_hotword_edit()

    def _apply_hotwords_now(self) -> None:
        """立即推给已加载的会话：不用重载模型，下一轮解码就用新表。"""
        try:
            self.settings = self._collect()
            self.settings.save()
        except Exception as exc:  # noqa: BLE001
            log.warning("保存配置失败：%s", exc)
        info: dict = {}
        try:
            info = self.engine.apply_hotwords()
        except Exception as exc:  # noqa: BLE001
            log.info("推送热词表失败：%s", exc)
        self._refresh_hotword_status(info)
        count = info.get("count", len(self._hotword_terms()))
        self._set_hotword_dirty(False)
        if info.get("loaded"):
            self.status_label.configure(text=tr("热词表已生效：{n} 条", n=count))
        else:
            self.status_label.configure(
                text=tr("已保存；模型未加载，热词表会在下次加载时带上"))

    def _refresh_hotword_status(self, info: dict | None = None) -> None:
        if not hasattr(self, "hotword_count"):
            return
        terms = self._hotword_terms()
        count = len(terms)
        if count > HOTWORD_WARN:
            text = (f"已输入 {count} 条 · 偏多：建议 40~60 条以内"
                    f"（cpu 后端每多一条约 +45 ms 预填充）")
            color = self.palette.danger
        else:
            text = f"已输入 {count} 条 · 建议 40~60 条以内"
            color = self.palette.text_dim
        extra = [f"实际生效 {min(count, HOTWORD_MAX)} 条" if count > HOTWORD_MAX else ""]
        self.hotword_count.configure(text=" · ".join(x for x in [text, *extra] if x),
                                     fg=color)

        enabled = True
        var = self.vars.get("hotword_enabled")
        if var is not None:
            try:
                enabled = bool(var.get())
            except tk.TclError:
                enabled = True
        asr = self.engine.asr
        if not enabled:
            state = "已关闭：整张表不生效（内容保留，勾上就恢复）。"
        elif asr is None:
            state = "模型未加载：下次加载时带上这张表。"
        elif getattr(asr, "supports_vocabulary", False):
            state = (f"已生效：当前会话在用 {len(asr.hotwords)} 条热词，"
                     f"改完直接热更新，不用重载模型。")
        else:
            state = "当前模型没有 vocabulary 能力，热词表不会生效（换支持该能力的模型才会变）。"
        self.hotword_state.configure(text=state)
