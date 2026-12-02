"""主窗口布局、主题、标签页切换与首页"""

from __future__ import annotations

import logging
import tkinter as tk
from tkinter import ttk

from ..export import exporters
from ..hotkey import (
    format_hotkey,
)
from ..i18n import apply_to_tree, current_language, set_language, tr, untr
from ..paths import history_path
from ..theme import (
    BASE_FONT,
    LevelBar,
    RoundButton,
    SegmentedTabs,
    StatusPill,
    apply_style,
    palette_for,
)
from .common import (
    STATUS_COLORS,
    StatusLabel,
    _TrLabel,
)

log = logging.getLogger("app")


class LayoutMixin:
    """主窗口布局、主题、标签页切换与首页（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 样式与布局 ----------
    def _tab_index(self, name: str) -> int:
        """按名字取分页序号。向导里跳页必须用它 —— 硬编码的数字会在加页后指错。"""
        try:
            labels = list(self.tabs_bar.labels)     # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            labels = []
        for index, label in enumerate(labels):
            if label == name or untr(label) == name:
                return index
        return 0

    def _switch_tab(self, index: int) -> None:
        self._hide_tip()
        frames = getattr(self, "_tab_frames", [])
        if 0 <= index < len(frames):
            # 六个页签以前是全叠在一起（tkraise 切），每次改窗口尺寸都要把六页
            # 全部重排一遍 —— 最大化时那 300~400 ms 有一大半花在这。
            # 现在只让当前页参与布局，其余 grid_remove。
            for position, frame in enumerate(frames):
                if position == index:
                    frame.grid()
                else:
                    frame.grid_remove()
            frames[index].tkraise()
        bar = getattr(self, "tabs_bar", None)
        # select() 会回调 _on_change（也就是本函数），索引不同才通知，否则无限递归
        if bar is not None and hasattr(bar, "select") and getattr(bar, "index", index) != index:
            bar.select(index)
        frame = frames[index] if 0 <= index < len(frames) else None
        self._active_scroll = self._tab_scroll.get(str(frame)) if frame is not None else None
        if index == 1 and hasattr(self, "_stat_cards"):
            self._refresh_stats()
        if index == self._tab_index("日志") and hasattr(self, "log_text"):
            self._refresh_log()

    def _cycle_theme(self) -> None:
        self._apply_theme("light" if self.palette.name == "dark" else "dark")

    # ---------- 界面语言 ----------
    def _i18n_wrap_labels(self) -> None:
        """给会动态改文案的 Label 套 tr 代理（见 _TrLabel）。重建界面后要重套。"""
        for attr in ("status_label", "model_label", "model_hint", "hotkey_label",
                     "hotkey_hint", "toast_title", "toast_detail", "table_hint",
                     "search_hint"):
            widget = getattr(self, attr, None)
            if widget is None or isinstance(widget, _TrLabel):
                continue
            setattr(self, attr, _TrLabel(widget))

    def _on_lang_change(self) -> None:
        """换界面语言：存盘 + 重建界面（同一条 _apply_theme 路径，不用重启）。

        注意：`_load_into_widgets` 回填下拉时会触发一次 trace，那时候控件正在
        重建中，这里必须判“真的变了”才动手，否则会把 Text 之类的旧引用打废。
        """
        raw = self.lang_var.get()
        code = (raw.split()[0] if raw else "zh").strip()
        if not code or (code == self.settings.ui_lang == current_language()):
            return
        # 第一次选界面语言：顺手把三条通道的语言对定下来。
        # 之后（换语言、再进向导）都不再改动 —— 用户改过的目标语言不能被覆盖。
        if self.settings.apply_first_run_languages(code):
            self._schedule_save()
        self.settings.ui_lang = set_language(code)
        self._schedule_save()
        self._apply_theme(self.settings.theme, force=True)

    def _apply_theme(self, name: str, force: bool = False) -> None:
        """换主题 = 换调色板 + 重建界面。

        逐个控件改色要维护一张长长的清单（还得记住哪些是 tk、哪些是 ttk），
        重建虽然闪一下，但永远不会漏色 —— 界面建起来本来就只要几十毫秒。
        """
        self._hide_tip()
        # 浮层（对话框/向导/教程）都画在主窗口里，重建会把它们连根拔掉：
        # 浮层都画在主窗口里，重建会连根拔掉；先收掉，重建后向导会重新画回来。
        try:
            self.host.close()
        except Exception:                       # noqa: BLE001
            pass
        try:
            self._stop_hotkey_record()          # 重建会把按钮拆掉，先撤掉按键钩子
        except Exception:                       # noqa: BLE001
            pass
        name = (name or "dark").strip().lower()
        if name not in ("dark", "light"):
            name = "dark"
        if not force and name == self.palette.name and getattr(self, "nb", None) is not None:
            return
        self.settings.theme = name
        self.palette = palette_for(name)
        self.vars = {}
        self.widgets = {}
        # 悬浮条是 root 的 Toplevel（胶囊本体 + 右端 grip 热区，两个都算）：
        # 重建界面时必须原样留下，否则换一次主题悬浮条的右键菜单就没了。
        keep = set()
        overlay = getattr(self, "overlay", None)
        if overlay is not None:
            for attr in ("win", "grip"):
                window = getattr(overlay, attr, None)
                if window is not None:
                    keep.add(window)
        chrome = getattr(self, "chrome", None)
        if chrome is not None:
            keep.add(chrome.bar)
            for _name, grip in getattr(chrome, "_grips", []):
                keep.add(grip)
        for child in list(self.root.winfo_children()):
            if child in keep:
                continue
            try:
                child.destroy()
            except Exception:  # noqa: BLE001
                pass
        # 换主题会把每一页都重建一遍。设置项由 _load_into_widgets 回填，
        # 但下面这些东西不在设置里，重建前要先抓在手上：
        #   * 控制页那张表（本次会话的记录）—— 不搬过去就等于点了「清空」；
        #   * 模型下载的进度条与状态文案 —— 不搬过去就回到 0，像是没在下。
        kept_rows = list(getattr(self, "_items", None) or [])
        kept_search = self._search_query()
        kept_model_note = self._model_hint_text()
        self._build_styles()
        self._build_layout()
        self._init_speaker_pin()
        self._load_into_widgets()
        self._restore_rows(kept_rows, kept_search)
        self._restore_model_progress(kept_model_note)
        try:
            self._apply_overlay_style()
        except Exception:  # noqa: BLE001
            pass
        wizard = getattr(self, "wizard", None)
        if wizard is not None:
            try:
                wizard.render()           # 文案跟着新语言重画，圈还圈在新控件上
            except Exception as exc:      # noqa: BLE001
                log.info("向导重画失败：%s", exc)
        self._close_changelog()           # 对话框没跟着重建，旧配色的直接关掉
        if self._toast_visible and self.update_info is not None:
            self._show_update_toast(self.update_info)
        self._schedule_save()

    def _build_styles(self) -> None:
        apply_style(self.root, self.palette)
        # 状态栏：字体保持原样（不设 font，等于跟 Dim 一样的默认字体），只按档位换颜色
        colors = STATUS_COLORS.get(self.palette.name, STATUS_COLORS["dark"])
        try:
            style = ttk.Style(self.root)
            style.configure("Status.TLabel", background=self.palette.bg,
                            foreground=colors["info"])
            style.configure("StatusWarn.TLabel", background=self.palette.bg,
                            foreground=colors["warn"])
            style.configure("StatusError.TLabel", background=self.palette.bg,
                            foreground=self.palette.danger)
        except Exception:                       # noqa: BLE001
            pass
        self._guard_wheel_on_inputs()

    def _guard_wheel_on_inputs(self) -> None:
        """滚轮滑过下拉框 / 数字框时只滚页面，绝不改里面的值。

        ttk 的类绑定 `<MouseWheel>` 会做两件事：Combobox 直接翻到下一项
        （readonly 也翻），Spinbox 加减一格。用户只是想把设置页滚下去，配置
        就被悄悄改了 —— 这是最常见的一种「误伤」，而且改完还不一定看得出。
        这里把这两条类绑定整条换掉（不是 add="+"，追加在原来的后面就来不及了），
        滚轮改成滚当前页，并 return "break" 吃掉这次事件。
        """
        for cls in ("TCombobox", "TSpinbox"):
            try:
                self.root.unbind_class(cls, "<MouseWheel>")
            except Exception:                   # noqa: BLE001
                pass
            try:
                self.root.bind_class(cls, "<MouseWheel>", self._on_wheel_over_input)
            except Exception:                   # noqa: BLE001
                pass

    def _on_wheel_over_input(self, event):
        """下拉框/数字框上的滚轮：滚页面，不碰控件自己的值。"""
        self._on_wheel(event)
        return "break"

    def _build_layout(self) -> None:
        pad = 16
        # ---- 顶部：品牌 + 状态胶囊 + 主按钮 + 主题切换 ----
        hero = ttk.Frame(self.root, style="Card.TFrame", padding=(22, 18))
        hero.pack(fill="x", padx=pad, pady=(pad, 10))

        left = ttk.Frame(hero, style="Card.TFrame")
        left.pack(side="left", fill="x", expand=True)
        ttk.Label(left, text="LCSAY", style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(left, text="说一句话，VRChat 气泡与悬浮条里直接出译文",
                  style="CardHint.TLabel").pack(anchor="w", pady=(2, 8))

        chips = ttk.Frame(left, style="Card.TFrame")
        chips.pack(anchor="w")
        self.status_pill = StatusPill(chips, self.palette, "就绪", "dim",
                                      bg=self.palette.surface)
        self.status_pill.pack(side="left")
        self.hotkey_label = ttk.Label(
            chips, text=tr("   热键 {hk}", hk=format_hotkey(self.settings.hotkey)),
            style="CardHint.TLabel")
        self.hotkey_label.pack(side="left")

        right = ttk.Frame(hero, style="Card.TFrame")
        right.pack(side="right")
        self.toggle_btn = RoundButton(
            right, "开始说话", self._toggle, self.palette, kind="primary",
            width=186, height=48, radius=12, font=(BASE_FONT, 12, "bold"),
            bg=self.palette.surface)
        self.toggle_btn.pack(side="right")
        self.theme_btn = RoundButton(
            right, tr("主题：{label}", label=tr(self.palette.label)),
            self._cycle_theme, self.palette,
            kind="ghost", width=126, height=34, radius=9,
            font=(BASE_FONT, 10), bg=self.palette.surface)
        self.theme_btn.pack(side="right", padx=(0, 10))

        # ---- 中部：实时字幕 + 电平 ----
        meter = ttk.Frame(self.root, style="Card.TFrame", padding=(22, 14))
        meter.pack(fill="x", padx=pad, pady=(0, 10))
        self.caption_label = ttk.Label(
            meter, text="按热键开始说话；字幕会在这里和屏幕底部同时出现",
            style="CardCaption.TLabel")
        self.caption_label.pack(fill="x", pady=(0, 10))
        self.level_bar = LevelBar(meter, self.palette, height=12,
                                  bg=self.palette.surface)
        self.level_bar.pack(fill="x")

        # ---- 页签（自绘分段控件 + 叠放的页面）----
        self.tabs_bar = SegmentedTabs(
            self.root, ["控制", "统计", "语音识别", "热词表", "图像识别",
                        "翻译", "输出", "日志", "关于"],
            self.palette, self._switch_tab)
        self.tabs_bar.pack(fill="x", padx=pad, pady=(0, 8))

        self.tab_host = ttk.Frame(self.root)
        self.tab_host.pack(fill="both", expand=True, padx=pad, pady=(0, 8))
        self.tab_host.rowconfigure(0, weight=1)
        self.tab_host.columnconfigure(0, weight=1)

        # 控制页的表格自适应高度，不套滚动；其余设置页在小窗口下会被裁掉，
        # 一律套「Canvas + 滚动条」，滚轮可用。
        self.tab_home = ttk.Frame(self.tab_host, padding=14)
        self.tab_stats, stats_body = self._scroll_tab(self.tab_host)
        self.tab_asr, asr_body = self._scroll_tab(self.tab_host)
        self.tab_hotword, hotword_body = self._scroll_tab(self.tab_host)
        self.tab_ocr, ocr_body = self._scroll_tab(self.tab_host)
        self.tab_translate, translate_body = self._scroll_tab(self.tab_host)
        self.tab_output, output_body = self._scroll_tab(self.tab_host)
        # 日志页不套滚动容器：里面的 Text 自己滚
        self.tab_log = ttk.Frame(self.tab_host, padding=14)
        self.tab_about, about_body = self._scroll_tab(self.tab_host)
        self._tab_frames = [self.tab_home, self.tab_stats, self.tab_asr,
                            self.tab_hotword, self.tab_ocr, self.tab_translate,
                            self.tab_output, self.tab_log, self.tab_about]
        for frame in self._tab_frames:
            frame.grid(row=0, column=0, sticky="nsew")
            frame.grid_remove()

        self._build_home(self.tab_home)
        self._build_stats(stats_body)
        self._build_stats_channels(stats_body)
        self._build_stt_model_section(asr_body)
        self._build_asr(asr_body)
        self._build_speaker_section(asr_body)
        self._build_hotwords(hotword_body)
        self._build_ocr(ocr_body)
        self._build_translate(translate_body)
        self._build_output(output_body)
        self._build_log(self.tab_log)
        self._build_about(about_body)

        self.nb = self.tabs_bar          # 兼容旧引用（_apply_theme 里判空用）
        self._switch_tab(0)

        bottom = ttk.Frame(self.root, padding=(pad + 2, 0, pad + 2, 10))
        bottom.pack(fill="x")
        self.status_label = StatusLabel(bottom, text="")
        self.status_label.pack(side="left")

        self._build_update_toast()

        self._i18n_wrap_labels()
        apply_to_tree(self.root)         # 静态文案整体过一遍当前语言

    # ---------- 滚动页 ----------
    def _scroll_tab(self, parent) -> tuple[ttk.Frame, ttk.Frame]:
        """把一个设置页包成可滚动容器，返回 (放进 tab_host 的容器, 放控件的内容帧)。

        小窗口下设置项会被裁掉，以前既看不见也滚不动；现在每页套一层
        Canvas + Scrollbar，滚轮由 _on_wheel 统一路由到当前页。
        """
        container = ttk.Frame(parent)
        canvas = tk.Canvas(container, highlightthickness=0, bd=0, bg=self.palette.bg)
        bar = ttk.Scrollbar(container, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        body = ttk.Frame(canvas, padding=14)
        window = canvas.create_window((0, 0), window=body, anchor="nw")

        def sync_scroll(_event=None) -> None:
            """滚动区只跟内容走；内容不到一屏就钉死在顶部。

            页面内容会因为开关变短（热词表 / 图像识别只剩一个开关），旧的滚动
            偏移或者旧的 scrollregion 留着，就会出现「上面明明没东西却能往上滚」。
            """
            try:
                box = canvas.bbox("all")
                canvas.configure(scrollregion=box or (0, 0, 0, 0))
                if not box or (box[3] - box[1]) <= canvas.winfo_height():
                    canvas.yview_moveto(0.0)
            except Exception:                   # noqa: BLE001
                pass

        body.bind("<Configure>", sync_scroll)

        def on_canvas_resize(event) -> None:
            try:
                canvas.itemconfigure(window, width=event.width)
            except Exception:                   # noqa: BLE001
                pass
            sync_scroll()

        canvas.bind("<Configure>", on_canvas_resize)

        if not hasattr(self, "_tab_scroll"):
            self._tab_scroll = {}
        self._tab_scroll[str(container)] = canvas
        return container, body

    def _scroll_to_top(self, frame) -> None:
        """把某一页的滚动位置拉回顶部。

        页面内容会因为开关而变短（热词表、图像识别都只剩一个开关），
        之前滚到下面的偏移会留着，看起来就是「只有一个按钮却在页面底下」。
        """
        canvas = getattr(self, "_tab_scroll", {}).get(str(frame))
        if canvas is None:
            return
        try:
            canvas.update_idletasks()
            canvas.yview_moveto(0.0)
        except Exception:                       # noqa: BLE001
            pass

    def _on_wheel(self, event) -> None:
        """滚轮统一路由：只滚当前页那块 canvas，内容不到一屏就一点都不动。"""
        canvas = getattr(self, "_active_scroll", None)
        if canvas is None or not canvas.winfo_exists():
            return
        try:
            box = canvas.bbox("all")
            if not box or (box[3] - box[1]) <= canvas.winfo_height():
                canvas.yview_moveto(0.0)        # 内容装得下：永远贴顶
                return
        except Exception:                       # noqa: BLE001
            return
        delta = int(-event.delta / 120) if event.delta else 1
        canvas.yview_scroll(delta, "units")

    def _build_home(self, parent: ttk.Frame) -> None:
        # 整页只有这一行抬头：左边标题，右边「搜索 + 三个同款按钮」贴到最右。
        # 搜索和导出是一类动作（都是「在已有内容里找 / 拿走」），没必要各占一行。
        head = ttk.Frame(parent)
        head.pack(fill="x", pady=(0, 8))
        ttk.Label(head, text="本次会话", style="H1.TLabel").pack(side="left")
        ttk.Label(head, text="双击任意一行展开完整内容",
                  style="Dim.TLabel").pack(side="left", padx=(12, 0))

        # 从右往左挂：先挂的贴最右，所以视觉顺序是 打开历史 → 导出 CSV → 导出 SRT
        buttons = [(item.button, lambda name=item.name: self._export_with(name))
                   for item in reversed(exporters())]
        buttons.append(("打开历史", lambda: self._open(history_path())))
        for text, command in buttons:
            RoundButton(head, text, command, self.palette, kind="secondary",
                        width=104, height=30, font=(BASE_FONT, 10),
                        bg=self.palette.bg).pack(side="right", padx=(8, 0))

        self.search_hint = ttk.Label(head, text="", style="Dim.TLabel")
        self.search_hint.pack(side="right", padx=(16, 4))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._filter_rows())
        self.search_entry = ttk.Entry(head, textvariable=self.search_var, width=24)
        self.search_entry.pack(side="right")
        ttk.Label(head, text="搜索", style="Dim.TLabel").pack(side="right", padx=(0, 6))

        row = ttk.Frame(parent)
        row.pack(side="bottom", fill="x", pady=(10, 0))
        RoundButton(row, "复制选中", self._copy_selected, self.palette, kind="secondary",
                    width=112, height=34, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left")
        RoundButton(row, "复制表格", self._copy_all, self.palette, kind="ghost",
                    width=112, height=34, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left", padx=8)
        RoundButton(row, "清空", self._clear_text, self.palette, kind="ghost",
                    width=76, height=34, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left")
        self.table_hint = ttk.Label(row, text="", style="Dim.TLabel")
        self.table_hint.pack(side="right")

        # 展开面板：双击一行时插在表格和按钮之间。Treeview 的行高是固定的，
        # 没有 wordwrap，所以「展开」做成表格下方的一块只读文本 —— 内容完整换行，
        # 列宽一个像素都不动。
        self.detail_box = tk.Frame(parent, bg=self.palette.surface_alt,
                                   highlightthickness=1,
                                   highlightbackground=self.palette.border)
        self.detail_text = tk.Text(self.detail_box, height=6, wrap="word", bd=0,
                                   highlightthickness=0, padx=12, pady=8,
                                   bg=self.palette.surface_alt, fg=self.palette.text,
                                   selectbackground=self.palette.border,
                                   font=(BASE_FONT, 10), cursor="arrow",
                                   state="disabled")
        self.detail_text.pack(fill="both", expand=True, side="left")
        self.detail_close = tk.Label(self.detail_box, text="✕",
                                     bg=self.palette.surface_alt,
                                     fg=self.palette.text_dim, cursor="hand2",
                                     font=(BASE_FONT, 11))
        self.detail_close.pack(side="right", anchor="n", padx=(0, 10), pady=8)
        self.detail_close.bind("<Button-1>", lambda _e: self._hide_detail())
        self._detail_open = ""

        box = tk.Frame(parent, bg=self.palette.surface, highlightthickness=1,
                       highlightbackground=self.palette.border)
        box.pack(fill="both", expand=True)
        self.table_box = box
        columns = ("time", "source", "src", "dst", "stt", "tr", "cb")
        self.table = ttk.Treeview(box, columns=columns, show="headings", height=12,
                                  selectmode="extended")
        self.table.heading("time", text="时间")
        self.table.heading("source", text="来源")
        self.table.heading("src", text="原文（STT/OCR）")
        self.table.heading("dst", text="译文")
        self.table.heading("stt", text="STT")
        self.table.heading("tr", text="翻译")
        self.table.heading("cb", text="chatbox")
        self.table.column("time", width=78, anchor="w", stretch=False)
        self.table.column("source", width=76, anchor="center", stretch=False)
        self.table.column("src", width=300, anchor="w", stretch=True)
        self.table.column("dst", width=300, anchor="w", stretch=True)
        self.table.column("stt", width=68, anchor="e", stretch=False)
        self.table.column("tr", width=68, anchor="e", stretch=False)
        self.table.column("cb", width=88, anchor="center", stretch=False)
        self.table.pack(fill="both", expand=True, side="left")
        scroll = ttk.Scrollbar(box, orient="vertical", command=self.table.yview)
        scroll.pack(side="right", fill="y")
        self.table.configure(yscrollcommand=scroll.set)
        self.table.tag_configure("odd", background=self.palette.surface)
        self.table.tag_configure("even", background=self.palette.surface_alt)
        self.table.bind("<Double-1>", self._on_row_double_click)
        self.table.bind("<Escape>", lambda _e: self._hide_detail())
        # Ctrl+C 复制选中行：Treeview 自己不绑这个键，按下去没反应会让人以为坏了。
        # 绑在表格上（不是 root），所以在搜索框里按 Ctrl+C 还是复制文字。
        for sequence in ("<Control-c>", "<Control-C>"):
            self.table.bind(sequence, self._on_copy_shortcut)
        self._row_index = 0
        self._items: list[dict] = []
        self._rows: dict[str, dict] = {}

    def _restore_rows(self, items: list[dict], query: str = "") -> None:
        """把重建之前那张表原样装回去。

        `_build_home` 会把 `_items` 清空（它以为自己在建一张新的空表），
        所以换主题/换界面语言等于替用户按了「清空本次会话」—— 这里补回来。
        """
        if not items:
            return
        try:
            self._items = []
            self._rows = {}
            for item in items:
                self._append_row(item)
            if query:
                self.search_var.set(query)     # 触发一次过滤，把搜索框的状态也还回去
            else:
                self._update_table_hint()
        except Exception as exc:                # noqa: BLE001
            log.info("恢复会话历史失败：%s", exc)
