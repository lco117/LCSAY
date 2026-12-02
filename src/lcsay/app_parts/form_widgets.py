"""表单控件工厂与「?」气泡提示"""

from __future__ import annotations

import logging
import tkinter as tk
from tkinter import ttk

from ..i18n import tr
from ..settings import (
    LANG_LABELS,
)
from ..theme import (
    BASE_FONT,
    ToggleSwitch,
)
from .common import (
    HELP_TIPS,
    TIP_LINGER_MS,
)

log = logging.getLogger("app")


class FormWidgetsMixin:
    """表单控件工厂与「?」气泡提示（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 控件工厂 ----------
    def _var(self, key: str, kind: str = "str"):
        make = {"str": tk.StringVar, "int": tk.IntVar, "bool": tk.BooleanVar}[kind]
        var = make()
        var.trace_add("write", lambda *_: self._schedule_save())
        self.vars[key] = var
        return var

    def _auto_kind(self, key: str) -> str:
        current = getattr(self.settings, key)
        if isinstance(current, bool):
            return "bool"
        if isinstance(current, int):
            return "int"
        return "str"

    def _entry(self, parent, row: int, key: str, width: int = 30, show: str | None = None):
        var = self._var(key)
        widget = ttk.Entry(parent, textvariable=var, width=width, show=show or "")
        widget.grid(row=row, column=1, sticky="we", pady=3)
        self.widgets[key] = widget
        return widget

    def _spin(self, parent, row: int, key: str, low, high, inc=1.0, width: int = 8):
        kind = "int" if isinstance(getattr(self.settings, key), int) else "str"
        var = (self._var(key, "int") if kind == "int" else tk.StringVar())
        if kind != "int":
            var.trace_add("write", lambda *_: self._schedule_save())
            self.vars[key] = var
        widget = ttk.Spinbox(parent, from_=low, to=high, increment=inc, width=width,
                             textvariable=var)
        widget.grid(row=row, column=1, sticky="w", pady=3)
        self.widgets[key] = widget
        return widget

    def _spin_in_row(self, parent, row: int, key: str, low, high, inc=1.0,
                     width: int = 6, column: int = 1):
        kind = "int" if isinstance(getattr(self.settings, key), int) else "str"
        var = self._var(key, "int") if kind == "int" else self._var(key)
        widget = ttk.Spinbox(parent, from_=low, to=high, increment=inc, width=width,
                             textvariable=var)
        widget.grid(row=row, column=column, sticky="w", pady=3)
        self.widgets[key] = widget
        return widget

    def _combo(self, parent, row: int, key: str, values: list[str], width: int = 26,
               labels: dict | None = None):
        var = self._var(key)
        widget = ttk.Combobox(parent, textvariable=var, values=values, width=width,
                              state="readonly")
        widget.grid(row=row, column=1, sticky="we", pady=3)
        widget.bind("<<ComboboxSelected>>", lambda _e: self._on_combo(key))
        self.widgets[key] = widget
        if labels:
            self.widgets[key + ":labels"] = labels  # type: ignore[assignment]
        return widget

    def _check(self, parent, row: int, key: str, text: str):
        var = self._var(key, "bool")
        tip = HELP_TIPS.get(text)
        if tip:
            # 有说明的行：开关和「?」都是 holder 的子控件（别先建在 parent 上再
            # pack(in_=...)：那样开关会拿到 parent 的几何管理，画不出来）
            holder = ttk.Frame(parent)
            holder.grid(row=row, column=0, columnspan=2, sticky="w", pady=3)
            widget = ToggleSwitch(holder, text, var, self.palette,
                                  command=lambda: self._on_check(key),
                                  bg=self.palette.bg)
            widget.pack(side="left")
            self._help_dot(holder, tip).pack(side="left", padx=(6, 0))
        else:
            widget = ToggleSwitch(parent, text, var, self.palette,
                                  command=lambda: self._on_check(key))
            widget.grid(row=row, column=0, columnspan=2, sticky="w", pady=3)
        self.widgets[key] = widget
        return widget

    def _hint(self, parent, row: int, text: str) -> None:
        ttk.Label(parent, text=text, style="Dim.TLabel").grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(0, 6))

    # ---------- 行首标签 + 「?」气泡 ----------
    def _field(self, parent, row: int, text: str, sticky: str = "w", column: int = 0):
        """设置项的行首标签；HELP_TIPS 里有这条就挂个「?」，点开是详细说明。"""
        holder = ttk.Frame(parent)
        holder.grid(row=row, column=column, sticky=sticky, pady=3, padx=(0, 10))
        label = ttk.Label(holder, text=text)
        label.pack(side="left", anchor="w")
        tip = HELP_TIPS.get(text)
        if tip:
            self._help_dot(holder, tip).pack(side="left", padx=(6, 0), anchor="n")
        return label

    def _help_dot(self, parent, tip: str):
        dot = tk.Label(parent, text="?", width=2, cursor="hand2", bd=0,
                       bg=self.palette.bg, fg=self.palette.text_dim,
                       font=(BASE_FONT, 9, "bold"), padx=1, pady=0)
        dot.bind("<Button-1>", lambda _e, w=dot, t=tip: self._toggle_tip(w, t))
        dot.bind("<Enter>", lambda _e, w=dot: w.configure(fg=self.palette.accent))
        dot.bind("<Leave>", lambda _e, w=dot: w.configure(fg=self.palette.text_dim))
        return dot

    def _toggle_tip(self, anchor, tip: str) -> None:
        """点同一个问号 = 收起；点另一个 = 换内容。"""
        if self._tip_anchor is anchor and self._tip_frame is not None:
            self._hide_tip()
            return
        self._show_tip(anchor, tip)

    def _show_tip(self, anchor, tip: str) -> None:
        """问号气泡：直接画在主窗口里，贴着问号下方。

        以前是独立 Toplevel + `grab_set()`。抓取是「切窗口后整个界面点不动」的元凶：
        抓取留在那个看不见的小窗口上，主窗口看着好好的，点哪儿都没反应。
        现在只是一个 Frame，靠 `place` 摆到问号下面；点别处由全局点击钩子收掉。
        气泡只在第一次点击时建，之后再点别的问号是**复用**同一个 Frame ——
        每点一次都 destroy + 重建会连带整窗重排，手感就是卡一下。
        """
        try:
            if not anchor.winfo_exists():
                return
        except tk.TclError:
            return
        job = getattr(self, "_tip_job", None)
        if job is not None:                     # 上一颗气泡的自动收起先撤掉
            try:
                self.root.after_cancel(job)
            except Exception:                   # noqa: BLE001
                pass
            self._tip_job = None
        p = self.palette
        frame = getattr(self, "_tip_frame", None)
        label = getattr(self, "_tip_label", None)
        try:
            alive = frame is not None and label is not None and frame.winfo_exists()
        except tk.TclError:
            alive = False
        if alive:
            label.configure(text=tr(tip))
        else:
            frame = tk.Frame(self.root, bg=p.surface_alt, highlightthickness=1,
                             highlightbackground=p.border)
            label = tk.Label(frame, text=tr(tip), wraplength=520, justify="left",
                             bg=p.surface_alt, fg=p.text, font=(BASE_FONT, 10),
                             padx=12, pady=10)
            label.pack(fill="both", expand=True)
            self._tip_frame, self._tip_label = frame, label
        frame.update_idletasks()
        width = min(frame.winfo_reqwidth(), max(200, self.root.winfo_width() - 16))
        height = frame.winfo_reqheight()
        x = anchor.winfo_rootx() - self.root.winfo_rootx()
        y = anchor.winfo_rooty() - self.root.winfo_rooty() + anchor.winfo_height() + 6
        x = max(8, min(x, self.root.winfo_width() - width - 8))
        if y + height > self.root.winfo_height() - 8:      # 下方放不下就翻到上面
            y = max(8, anchor.winfo_rooty() - self.root.winfo_rooty() - height - 6)
        frame.place(x=x, y=y, width=width, height=height)
        frame.lift()
        self._tip_anchor = anchor
        self._tip_job = self.root.after(TIP_LINGER_MS, self._hide_tip)

    def _on_global_click(self, event) -> None:
        """任何点击都可能该收掉问号气泡（气泡自己身上的除外）。

        bind_all 排在控件自己的绑定之后：点「?」时 `_toggle_tip` 刚把气泡画出来，
        马上就被这里收掉，界面看起来就是「点了没反应」。所以点中当前锚点直接放过。
        """
        frame = getattr(self, "_tip_frame", None)
        if frame is None:
            return
        if getattr(event, "widget", None) is getattr(self, "_tip_anchor", None):
            return
        widget = getattr(event, "widget", None)
        while widget is not None:
            if widget is frame:
                return
            widget = getattr(widget, "master", None)
        self._hide_tip()

    def _hide_tip(self) -> None:
        job = getattr(self, "_tip_job", None)
        self._tip_job = None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:                   # noqa: BLE001
                pass
        frame = getattr(self, "_tip_frame", None)
        self._tip_frame, self._tip_label, self._tip_anchor = None, None, None
        if frame is not None:
            try:
                frame.destroy()
            except tk.TclError:
                pass

    # ---------- 分区卡片 ----------
    def _section(self, parent, title: str, hint: str = "") -> ttk.Frame:
        """在既有内容下方追加一个分区卡片。

        必须用 grid：同一个父容器里混用 pack 与 grid 会直接抛 TclError
        （`_scroll_tab` 的 body 已经用 grid 摆了控件）。行号从一个很大的数
        往后排，这样不用数上面到底有多少行。
        """
        card = ttk.Frame(parent, style="Card.TFrame", padding=12)
        # 同一个父容器不能混用 pack 与 grid：统计页的 body 是 pack 摆的，
        # 设置页的 body 是 grid 摆的，这里按已有子控件判断，两种都支持。
        existing = []
        for getter in ("pack_slaves", "grid_slaves"):
            try:
                existing.extend(getattr(parent, getter)() or [])
            except Exception:  # noqa: BLE001
                pass
        if existing and parent.pack_slaves():
            card.pack(fill="x", pady=(14, 2))
        else:
            row = getattr(self, "_section_row", 900)
            self._section_row = row + 1
            card.grid(row=row, column=0, columnspan=2, sticky="we", pady=(14, 2))
        ttk.Label(card, text=tr(title), style="CardTitle.TLabel").pack(anchor="w")
        if hint:
            ttk.Label(card, text=tr(hint), style="CardHint.TLabel",
                      wraplength=760, justify="left").pack(anchor="w", pady=(2, 0))
        body = ttk.Frame(card, style="Card.TFrame")
        body.pack(fill="x", pady=(8, 0))
        body.columnconfigure(1, weight=1)
        return body

    def _lang_combo_row(self, body, row: int, text: str, source_attr: str,
                        target_attr: str, allow_auto: bool) -> None:
        """一行两个语言下拉：源 → 目标。值形如 "zh 中文"，保存时取第一段。"""
        self._field(body, row, text)
        holder = ttk.Frame(body, style="Card.TFrame")
        holder.grid(row=row, column=1, sticky="we", pady=3)
        values = [f"{code} {tr(name)}" for code, name in LANG_LABELS.items()]
        if allow_auto:
            values = [f"auto {tr('自动')}", *values]
        source_var = tk.StringVar()
        target_var = tk.StringVar()
        for var in (source_var, target_var):
            var.trace_add("write", lambda *_: self._schedule_save())
        setattr(self, source_attr, source_var)
        setattr(self, target_attr, target_var)
        ttk.Combobox(holder, textvariable=source_var, state="readonly", width=16,
                     values=values).pack(side="left")
        ttk.Label(holder, text="→").pack(side="left", padx=6)
        ttk.Combobox(holder, textvariable=target_var, state="readonly", width=16,
                     values=[v for v in values if not v.startswith("auto ")]
                     ).pack(side="left")
