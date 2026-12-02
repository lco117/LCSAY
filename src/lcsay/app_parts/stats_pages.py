"""统计页与分通道统计"""

from __future__ import annotations

import logging
import tkinter as tk
from tkinter import ttk

from ..i18n import tr
from ..theme import (
    BASE_FONT,
)
from .common import (
    CHANNEL_ROWS,
    STATUS_COLORS,
    _mix,
)

log = logging.getLogger("app")


class StatsMixin:
    """统计页与分通道统计（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 统计页：分通道 ----------
    def _build_stats_channels(self, parent) -> None:
        body = self._section(
            parent, "分通道统计",
            "麦克风、扬声器通道、屏幕文字走的是三条链路，延迟不放在一起平均："
            "麦克风一条慢与扬声器一条慢是两回事。左边的环是句数占比，"
            "右边每一路各有两条横条，比的是这一路的平均识别 / 平均翻译耗时。")
        wrap = ttk.Frame(body, style="Card.TFrame")
        wrap.grid(row=0, column=0, columnspan=2, sticky="we")
        self.stats_channel_pie = tk.Canvas(
            wrap, width=200, height=200, highlightthickness=0, bd=0,
            bg=self.palette.surface)
        self.stats_channel_pie.pack(side="left")
        self.stats_channel_bars = tk.Canvas(
            wrap, height=200, highlightthickness=0, bd=0, bg=self.palette.surface)
        self.stats_channel_bars.pack(side="left", fill="both", expand=True, padx=(18, 0))
        self.stats_channel_bars.bind("<Configure>", lambda _e: self._refresh_stats_soon())

    def _channel_color(self, key: str) -> str:
        """每个通道一个固定的颜色：饼图、横条、控制页那列用的是同一套。"""
        p = self.palette
        if key == "speaker":
            return p.ok
        if key == "ocr":
            return STATUS_COLORS.get(p.name, STATUS_COLORS["dark"])["warn"]
        if key == "mic":
            return p.accent
        return p.text_dim

    def _refresh_channel_stats(self, summary: dict | None = None) -> None:
        pie = getattr(self, "stats_channel_pie", None)
        bars = getattr(self, "stats_channel_bars", None)
        if pie is None or bars is None:
            return
        data = (summary or {}).get("channels") or {}
        self._draw_channel_donut(data)
        self._draw_channel_bars(data)

    def _channel_rows(self, data: dict) -> list[tuple[str, str, dict]]:
        """三个通道固定三行（哪怕这一路一句都没有），顺序就是使用频率的顺序。"""
        return [(key, label, dict(data.get(key) or {})) for key, label in CHANNEL_ROWS]

    def _draw_channel_donut(self, data: dict) -> None:
        canvas = self.stats_channel_pie
        canvas.delete("all")
        p = self.palette
        size = 200
        cx = cy = size / 2
        radius = 74
        ring = 20
        rows = self._channel_rows(data)
        total = sum(int(info.get("sentences") or 0) for _k, _l, info in rows)
        if total <= 0:
            canvas.create_oval(cx - radius, cy - radius, cx + radius, cy + radius,
                               outline=p.track, width=ring)
            canvas.create_text(cx, cy - 6, text=tr("还没有数据"), fill=p.text_dim,
                               font=("TkDefaultFont", 10))
            canvas.create_text(cx, cy + 12, text=tr("说几句话就有了"), fill=p.text_dim,
                               font=("TkDefaultFont", 9))
            return
        # 从 12 点方向顺时针：起始角取 90 再逐段減掉，视觉上最像常见的环形图
        start = 90.0
        box = (cx - radius, cy - radius, cx + radius, cy + radius)
        drawn = 0
        for key, _label, info in rows:
            count = int(info.get("sentences") or 0)
            if count <= 0:
                continue
            extent = -360.0 * count / total
            # 只剩最后一段时补足整圈：浮点误差会留一条一像素的缝
            drawn += 1
            remaining = sum(1 for _k, _l, i in rows if int(i.get("sentences") or 0) > 0) - drawn
            if remaining == 0:
                extent = -(360.0 - (90.0 - start) % 360.0) if start != 90.0 else -360.0
            canvas.create_arc(*box, start=start, extent=extent, style="arc",
                              outline=self._channel_color(key), width=ring)
            start += extent
        canvas.create_text(cx, cy - 12, text=f"{total:,}", fill=p.text,
                           font=(BASE_FONT, 20, "bold"))
        canvas.create_text(cx, cy + 12, text=tr("总句数"), fill=p.text_dim,
                           font=(BASE_FONT, 9))

    def _draw_channel_bars(self, data: dict) -> None:
        canvas = self.stats_channel_bars
        canvas.delete("all")
        p = self.palette
        width = max(320, canvas.winfo_width())
        height = max(160, canvas.winfo_height())
        rows = self._channel_rows(data)
        total = sum(int(info.get("sentences") or 0) for _k, _l, info in rows)
        peak_stt = max([float(i.get("avg_stt_ms") or 0) for _k, _l, i in rows] + [1.0])
        peak_tr = max([float(i.get("avg_translate_ms") or 0) for _k, _l, i in rows] + [1.0])
        row_h = (height - 10) / max(1, len(rows))
        bar_x = 62
        value_w = 74
        bar_max = max(40.0, width - bar_x - value_w)
        bar_h = 7
        for index, (key, label, info) in enumerate(rows):
            y = 6 + index * row_h
            color = self._channel_color(key)
            count = int(info.get("sentences") or 0)
            share = (count / total * 100.0) if total else 0.0
            canvas.create_oval(8, y + 3, 18, y + 13, fill=color, outline="")
            canvas.create_text(24, y + 8, anchor="w", text=tr(label), fill=p.text,
                               font=(BASE_FONT, 10, "bold"))
            canvas.create_text(width - 4, y + 8, anchor="e",
                               text=(tr("{n} 句 · {pct}%").format(n=count, pct=f"{share:.0f}")
                                     if count else tr("0 句")),
                               fill=p.text_dim, font=(BASE_FONT, 9))
            for line, name, value, peak in (
                    (1, "识别", float(info.get("avg_stt_ms") or 0), peak_stt),
                    (2, "翻译", float(info.get("avg_translate_ms") or 0), peak_tr)):
                by = y + 24 + (line - 1) * (bar_h + 8)
                canvas.create_text(24, by + bar_h / 2, anchor="w", text=tr(name),
                                   fill=p.text_dim, font=(BASE_FONT, 8))
                canvas.create_rectangle(bar_x, by, bar_x + bar_max, by + bar_h,
                                        fill=p.track, outline="")
                fill_w = bar_max * (value / peak) if (peak and value) else 0.0
                if fill_w >= 1:
                    fill = color if line == 1 else _mix(color, p.surface, 0.45)
                    canvas.create_rectangle(bar_x, by, bar_x + max(2.0, fill_w),
                                            by + bar_h, fill=fill, outline="")
                canvas.create_text(width - 4, by + bar_h / 2, anchor="e",
                                   text=f"{round(value)} ms" if value else "—",
                                   fill=p.text if value else p.text_dim,
                                   font=(BASE_FONT, 8))

    def _build_stats(self, parent: ttk.Frame) -> None:
        head = ttk.Frame(parent)
        head.pack(fill="x", pady=(0, 10))
        ttk.Label(head, text="统计", style="H1.TLabel").pack(side="left")
        ttk.Label(head, text="统计只记数字，不记任何文本内容。",
                  style="Dim.TLabel").pack(side="left", padx=(12, 0))
        self.stats_head = head

        cards = ttk.Frame(parent)
        cards.pack(fill="x")
        self.stats_cards = cards
        self._stat_cards = {}
        specs = [("sentences", "总句数"), ("chars_target", "总字数"),
                 ("recording", "累计说话"), ("active_days", "使用天数"),
                 ("avg_stt", "平均识别"), ("avg_translate", "平均翻译"),
                 ("guard_rejected", "守卫拦截"), ("sessions", "会话数")]
        for i, (key, label) in enumerate(specs):
            card = ttk.Frame(cards, style="Card.TFrame", padding=(14, 10))
            card.grid(row=i // 4, column=i % 4, sticky="we", padx=(0, 8), pady=(0, 8))
            value = ttk.Label(card, text="—", style="CardTitle.TLabel")
            value.pack(anchor="w")
            ttk.Label(card, text=label, style="CardHint.TLabel").pack(anchor="w")
            self._stat_cards[key] = value
        for col in range(4):
            cards.columnconfigure(col, weight=1)

        charts = ttk.Frame(parent)
        charts.pack(fill="both", expand=True, pady=(6, 0))
        self.stats_charts = charts

        left = ttk.Frame(charts)
        left.pack(side="left", fill="both", expand=True)
        ttk.Label(left, text="最近 14 天", style="Dim.TLabel").pack(anchor="w")
        self.stats_days = tk.Canvas(left, height=180, highlightthickness=0, bd=0,
                                    bg=self.palette.surface)
        self.stats_days.pack(fill="both", expand=True, pady=(6, 0))
        self.stats_days.bind("<Configure>", lambda _e: self._refresh_stats_soon())

        right = ttk.Frame(charts, width=330)
        right.pack(side="left", fill="y", padx=(18, 0))
        right.pack_propagate(False)
        ttk.Label(right, text="目标语言分布", style="Dim.TLabel").pack(anchor="w")
        self.stats_langs = tk.Canvas(right, height=180, width=310, highlightthickness=0,
                                     bd=0, bg=self.palette.surface)
        self.stats_langs.pack(fill="both", expand=True, pady=(6, 0))

        self.stats_misc = ttk.Label(parent, text="", style="Dim.TLabel", justify="left",
                                    wraplength=1040)
        self.stats_misc.pack(anchor="w", fill="x", pady=(10, 0))
        def _sync_wrap(event) -> None:
            width = max(320, event.width - 40)
            if abs(getattr(self, "_misc_wrap", 0) - width) > 8:
                self._misc_wrap = width
                self.stats_misc.configure(wraplength=width)

        parent.bind("<Configure>", _sync_wrap, add="+")

    def _refresh_stats_soon(self, delay_ms: int = 140) -> None:
        """尺寸变化时不要立刻重画图表：等稳定下来再刷一次。"""
        job = getattr(self, "_stats_after", None)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:                   # noqa: BLE001
                pass
        self._stats_after = self.root.after(delay_ms, self._refresh_stats)

    def _refresh_stats(self) -> None:
        self._stats_after = None
        if not hasattr(self, "_stat_cards") or getattr(self, "_stats_busy", False):
            return
        self._stats_busy = True
        try:
            self._refresh_stats_inner()
        finally:
            self._stats_busy = False

    def _refresh_stats_inner(self) -> None:
        try:
            summary = self.engine.stats.summary()
        except Exception:  # noqa: BLE001
            return
        try:
            self._refresh_channel_stats(summary)
        except Exception as exc:            # noqa: BLE001 - 统计页崩了不该连累其他页
            log.info("刷新分通道统计失败：%s", exc)

        def fmt_int(value) -> str:
            return f"{int(value or 0):,}"

        def fmt_dur(seconds: float) -> str:
            total = int(float(seconds or 0))
            hours, rest = divmod(total, 3600)
            minutes, secs = divmod(rest, 60)
            if hours:
                return f"{hours} h {minutes:02d} m"
            if minutes:
                return f"{minutes} m {secs:02d} s"
            return f"{secs} s"

        def fmt_ms(value: float) -> str:
            return f"{round(value or 0)} ms"

        cards = self._stat_cards
        cards["sentences"].configure(text=fmt_int(summary["sentences"]))
        cards["chars_target"].configure(text=fmt_int(summary["chars_target"]))
        cards["recording"].configure(text=fmt_dur(summary["recording_seconds"]))
        cards["active_days"].configure(text=fmt_int(summary["active_days"]))
        cards["avg_stt"].configure(text=fmt_ms(summary["avg_stt_ms"]))
        cards["avg_translate"].configure(text=fmt_ms(summary["avg_translate_ms"]))
        cards["guard_rejected"].configure(text=fmt_int(summary["guard_rejected"]))
        cards["sessions"].configure(text=fmt_int(summary["sessions"]))

        self._draw_day_bars(summary["recent_days"])
        self._draw_lang_bars(summary["by_target"])

        parts = [
            f"{tr('最长一次')} {fmt_dur(summary['longest_session'])}",
            f"{tr('每分钟字数')} {summary['chars_per_minute']:.0f}",
            f"{tr('最佳单日')} {summary['best_day'] or '—'} ({summary['best_day_sentences']})",
            f"{tr('重试')} {summary['retries']}",
            f"{tr('失败')} {summary['failed']}",
            f"{tr('chatbox 发送')} {summary['osc_sent']}",
            f"{tr('剪贴板写入')} {summary['clipboard_writes']}",
            f"{tr('模型加载')} {summary['model_loads']} · {summary['asr_backend'] or '—'}",
            f"{tr('首次使用')} {summary['first_used'] or '—'}",
        ]
        self.stats_misc.configure(text="   ·   ".join(parts))

    def _draw_day_bars(self, data) -> None:
        canvas = self.stats_days
        canvas.delete("all")
        width = max(240, canvas.winfo_width())
        height = max(120, canvas.winfo_height())
        p = self.palette
        pad_l, pad_r, pad_t, pad_b = 8, 8, 10, 22
        plot_w = max(10, width - pad_l - pad_r)
        plot_h = max(10, height - pad_t - pad_b)
        if not data:
            canvas.create_text(width / 2, height / 2, text=tr("还没有数据：说几句话就有了。"),
                               fill=p.text_dim, font=("TkDefaultFont", 10))
            return
        peak = max([n for _, n in data] + [1])
        slot = plot_w / len(data)
        bar_w = max(6, slot * 0.55)
        base = pad_t + plot_h
        for i, (day, count) in enumerate(data):
            x = pad_l + slot * (i + 0.5)
            bar_h = plot_h * (count / peak) if count else 0
            canvas.create_rectangle(x - bar_w / 2, base - bar_h, x + bar_w / 2, base,
                                    fill=p.accent if count else p.surface_alt, outline="")
            if count:
                canvas.create_text(x, base - bar_h - 7, text=str(count),
                                   fill=p.text_dim, font=("TkDefaultFont", 8))
            if i % 2 == 0 or i == len(data) - 1:
                canvas.create_text(x, base + 10, text=day[5:], fill=p.text_dim,
                                   font=("TkDefaultFont", 8))
        canvas.create_line(pad_l, base, pad_l + plot_w, base, fill=p.border)

    def _draw_lang_bars(self, mapping: dict) -> None:
        canvas = self.stats_langs
        canvas.delete("all")
        width = max(200, canvas.winfo_width())
        p = self.palette
        if not mapping:
            canvas.create_text(width / 2, 60, text=tr("还没有数据：说几句话就有了。"),
                               fill=p.text_dim, font=("TkDefaultFont", 10))
            return
        rows = sorted(mapping.items(), key=lambda kv: kv[1], reverse=True)[:7]
        peak = max(n for _, n in rows) or 1
        label_w, row_h = 54, 22
        bar_max = max(40, width - label_w - 46)
        for i, (code, count) in enumerate(rows):
            y = 6 + i * row_h
            canvas.create_text(4, y + 7, anchor="w", text=str(code).upper(), fill=p.text,
                               font=("TkDefaultFont", 9, "bold"))
            bar_w = max(3, bar_max * (count / peak))
            canvas.create_rectangle(label_w, y, label_w + bar_w, y + 14,
                                    fill=p.accent, outline="")
            canvas.create_text(label_w + bar_w + 8, y + 7, anchor="w", text=str(count),
                               fill=p.text_dim, font=("TkDefaultFont", 9))
