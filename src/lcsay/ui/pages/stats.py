"""统计页：八张数字卡、最近 14 天、目标语言分布、使用日历、活跃时段、常去的世界、常聊的人、
说和听的语言、分通道统计、杂项一行。

时段 / 世界 / 人 / 语言从会话历史里算（后台线程），其余是 `stats.json` 里的计数。
"""

from __future__ import annotations

import logging
import math
import threading

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...history_insights import collect
from ...i18n import tr
from ...settings import LANG_LABELS
from ...ui_common import CHANNEL_ROWS, _mix
from ..context import AppContext
from ..dialogs.recap import show_recap
from ..forms import Card
from ..theme import Tokens, current_tokens
from ..widgets.stat_charts import NO_DATA, Bars, Chart, Heatmap, RankBars, Slot, font
from . import Page, PageSpec

log = logging.getLogger("ui.stats")

CARD_SPECS = (("sentences", "总句数"), ("chars_target", "总字数"),
              ("recording", "累计说话"), ("active_days", "使用天数"),
              ("avg_stt", "平均识别"), ("avg_translate", "平均翻译"),
              ("guard_rejected", "守卫拦截"), ("sessions", "会话数"))
TRENDS = (("recent_days", "句数"), ("recent_chars", "字数"), ("recent_seconds", "时长"))


def channel_color(key: str, t: Tokens) -> str:
    """每个通道一个固定的颜色：环、横条用的是同一套。"""
    return {"mic": t.accent, "speaker": t.ok, "ocr": t.warn}.get(key, t.dim)


def fmt_int(value: object) -> str:
    return f"{int(value or 0):,}"                              # type: ignore[call-overload]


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


class LangBars(Chart):
    """目标语言分布：前 7 种。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(180, parent)
        self.rows: list[tuple[str, int]] = []

    def set_data(self, mapping: dict) -> None:
        self.rows = sorted(((str(k), int(v or 0)) for k, v in (mapping or {}).items()),
                           key=lambda kv: kv[1], reverse=True)[:7]
        self.update()

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.rows:
            self._empty(painter, NO_DATA)
            return
        peak = max(n for _, n in self.rows) or 1
        label_w, row_h = 54, 24
        bar_max = max(40, self.width() - label_w - 50)
        for i, (code, count) in enumerate(self.rows):
            y = 6 + i * row_h
            painter.setPen(QColor(t.text))
            painter.setFont(font(13, bold=True))
            painter.drawText(QRectF(4, y - 1, label_w, 18),
                             int(Qt.AlignmentFlag.AlignVCenter), code.upper())
            bar_w = max(3.0, bar_max * (count / peak))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t.accent))
            painter.drawRoundedRect(QRectF(label_w, y + 1, bar_w, 14), 3, 3)
            painter.setPen(QColor(t.dim))
            painter.setFont(font(13))
            painter.drawText(QRectF(label_w + bar_w + 8, y - 1, 60, 18),
                             int(Qt.AlignmentFlag.AlignVCenter), str(count))


def _channel_rows(data: dict) -> list[tuple[str, str, dict]]:
    """三个通道固定三行（哪怕这一路一句都没有）。"""
    return [(key, label, dict(data.get(key) or {})) for key, label in CHANNEL_ROWS]


class ChannelDonut(QWidget):
    """句数占比的环：从 12 点方向顺时针。"""

    SIZE = 200

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.data: dict = {}

    def set_data(self, data: dict) -> None:
        self.data = dict(data or {})
        self.update()

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        radius, ring = 74, 20
        center = self.SIZE / 2
        box = QRectF(center - radius, center - radius, radius * 2, radius * 2)
        rows = _channel_rows(self.data)
        total = sum(int(info.get("sentences") or 0) for _k, _l, info in rows)
        pen = QPen(QColor(t.track), ring)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        painter.setPen(pen)
        painter.drawEllipse(box)
        if total <= 0:
            painter.setPen(QColor(t.dim))
            painter.setFont(font(14))
            painter.drawText(QRectF(0, center - 21, self.SIZE, 20),
                             int(Qt.AlignmentFlag.AlignCenter), tr("还没有数据"))
            painter.setFont(font(13))
            painter.drawText(QRectF(0, center + 2, self.SIZE, 18),
                             int(Qt.AlignmentFlag.AlignCenter), tr("说几句话就有了"))
            return
        start = 90 * 16                          # Qt 的角度单位是 1/16 度，逆时针为正
        for key, _label, info in rows:
            count = int(info.get("sentences") or 0)
            if count <= 0:
                continue
            span = -round(360 * 16 * count / total)
            pen.setColor(QColor(channel_color(key, t)))
            painter.setPen(pen)
            painter.drawArc(box, start, span)
            start += span
        painter.setPen(QColor(t.text))
        painter.setFont(font(26, bold=True))
        painter.drawText(QRectF(0, center - 30, self.SIZE, 32),
                         int(Qt.AlignmentFlag.AlignCenter), f"{total:,}")
        painter.setPen(QColor(t.dim))
        painter.setFont(font(13))
        painter.drawText(QRectF(0, center + 4, self.SIZE, 18),
                         int(Qt.AlignmentFlag.AlignCenter), tr("总句数"))


class ChannelBars(Chart):
    """每一路两条横条：平均识别 / 平均翻译耗时。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(200, parent)
        self.data: dict = {}

    @staticmethod
    def bar_origin() -> int:
        """横条从哪开始：左边要放得下当前语言里最长的行名（德语「翻译」是 Übersetzen）。"""
        metrics = QFontMetricsF(font(12))
        widest = max(metrics.horizontalAdvance(tr(name)) for name in ("识别", "翻译"))
        return max(62, 24 + math.ceil(widest) + 8)

    def set_data(self, data: dict) -> None:
        self.data = dict(data or {})
        self.update()

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width, height = self.width(), self.height()
        rows = _channel_rows(self.data)
        total = sum(int(info.get("sentences") or 0) for _k, _l, info in rows)
        peak_stt = max([float(i.get("avg_stt_ms") or 0) for _k, _l, i in rows] + [1.0])
        peak_tr = max([float(i.get("avg_translate_ms") or 0) for _k, _l, i in rows] + [1.0])
        row_h = (height - 10) / max(1, len(rows))
        bar_x, value_w, bar_h = self.bar_origin(), 74, 7
        bar_max = max(40.0, width - bar_x - value_w)
        right = QRectF(0, 0, width - 4, 0)
        for index, (key, label, info) in enumerate(rows):
            y = 6 + index * row_h
            color = QColor(channel_color(key, t))
            count = int(info.get("sentences") or 0)
            share = (count / total * 100.0) if total else 0.0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QRectF(8, y + 3, 10, 10))
            painter.setPen(QColor(t.text))
            painter.setFont(font(14, bold=True))
            painter.drawText(QRectF(24, y - 2, width, 20), int(Qt.AlignmentFlag.AlignVCenter),
                             tr(label))
            painter.setPen(QColor(t.dim))
            painter.setFont(font(13))
            share_text = (tr("{n} 句 · {pct}%").format(n=count, pct=f"{share:.0f}")
                          if count else tr("0 句"))
            painter.drawText(QRectF(0, y - 1, right.width(), 18),
                             int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                             share_text)
            for line, name, value, peak in (
                    (1, "识别", float(info.get("avg_stt_ms") or 0), peak_stt),
                    (2, "翻译", float(info.get("avg_translate_ms") or 0), peak_tr)):
                by = y + 24 + (line - 1) * (bar_h + 8)
                painter.setPen(QColor(t.dim))
                painter.setFont(font(12))
                painter.drawText(QRectF(24, by - 5, bar_x - 24, bar_h + 10),
                                 int(Qt.AlignmentFlag.AlignVCenter), tr(name))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(t.track))
                painter.drawRoundedRect(QRectF(bar_x, by, bar_max, bar_h), 3, 3)
                fill_w = bar_max * (value / peak) if (peak and value) else 0.0
                if fill_w >= 1:
                    fill = color if line == 1 else QColor(_mix(color.name(), t.surface, 0.45))
                    painter.setBrush(fill)
                    painter.drawRoundedRect(QRectF(bar_x, by, max(2.0, fill_w), bar_h), 3, 3)
                painter.setPen(QColor(t.text if value else t.dim))
                painter.drawText(QRectF(0, by - 4, right.width(), bar_h + 8),
                                 int(Qt.AlignmentFlag.AlignRight
                                     | Qt.AlignmentFlag.AlignVCenter),
                                 f"{round(value)} ms" if value else "—")


class StatsPage(Page):
    #: 后台从会话历史里算完了（dict；读不了是 None）
    insights_ready = Signal(object)

    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        head = QHBoxLayout()
        title = QLabel(tr("统计"), self)
        title.setProperty("role", "h1")
        note = QLabel(tr("只在本机统计；世界、人和语言从会话历史里读。"), self)
        note.setProperty("role", "dim")
        head.addWidget(title)
        head.addSpacing(12)
        head.addWidget(note, 0, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
        self.share = QPushButton(tr("做成图片"), self)
        self.share.setToolTip(tr("把这个月、今年或全部的聊天统计排成一张图，存下来或发给朋友"))
        self.share.clicked.connect(lambda: show_recap(ctx))
        head.addWidget(self.share)
        self.body.addLayout(head)
        #: 向导「看看用了多少」那一步要整块框住的控件
        self.wizard_anchors: list[QWidget] = [title]

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        self.cards: dict[str, QLabel] = {}
        for i, (key, label) in enumerate(CARD_SPECS):
            card = QFrame(self)
            card.setProperty("role", "card")
            lay = QVBoxLayout(card)
            lay.setContentsMargins(16, 12, 16, 12)
            lay.setSpacing(2)
            value = QLabel("—", card)
            value.setProperty("role", "stat")
            hint = QLabel(tr(label), card)
            hint.setProperty("role", "hint")
            lay.addWidget(value)
            lay.addWidget(hint)
            grid.addWidget(card, i // 4, i % 4)
            self.cards[key] = value
            self.wizard_anchors.append(card)
        for col in range(4):
            grid.setColumnStretch(col, 1)
        self.body.addLayout(grid)

        charts = QHBoxLayout()
        charts.setSpacing(14)
        days_card = Card("最近 14 天", parent=self)
        switches = QHBoxLayout()
        switches.setSpacing(4)
        self.trend = QButtonGroup(self)
        for index, (_key, label) in enumerate(TRENDS):
            button = QPushButton(tr(label), days_card)
            button.setProperty("kind", "segment")
            button.setCheckable(True)
            button.setChecked(index == 0)
            self.trend.addButton(button, index)
            switches.addWidget(button)
        switches.addStretch(1)
        self.trend.idClicked.connect(lambda _i: self._show_trend())
        days_card.grid.addLayout(switches, 2, 0, 1, 2)
        self.days = Bars(parent=days_card)
        days_card.grid.addWidget(self.days, 3, 0, 1, 2)
        self._summary: dict = {}
        langs_card = Card("目标语言分布", parent=self)
        langs_card.setFixedWidth(340)
        self.langs = LangBars(langs_card)
        langs_card.grid.addWidget(self.langs, 2, 0, 1, 2)
        charts.addWidget(days_card, 1)
        charts.addWidget(langs_card)
        self.body.addLayout(charts)

        self._build_insights()

        channels = Card("分通道统计",
                        "三条链路分开统计。", more='麦克风、扬声器通道、屏幕文字走的是三条链路，延迟不放在一起平均：麦克风一条慢与扬声器一条慢是两回事。左边的环是句数占比，右边每一路各有两条横条，比的是这一路的平均识别 / 平均翻译耗时。',  # noqa: E501
                        parent=self)
        holder = QWidget(channels)
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 4, 0, 0)
        row.setSpacing(18)
        self.donut = ChannelDonut(holder)
        self.channel_bars = ChannelBars(holder)
        row.addWidget(self.donut)
        row.addWidget(self.channel_bars, 1)
        channels.grid.addWidget(holder, 2, 0, 1, 2)
        self.body.addWidget(channels)

        self.misc = QLabel("", self)
        self.misc.setProperty("role", "dim")
        self.misc.setWordWrap(True)
        self.body.addWidget(self.misc)
        self.wizard_anchors += [days_card, langs_card, channels, self.misc]
        self.body.addStretch(1)

        ctx.theme_changed.connect(self._on_theme)
        if ctx.session is not None:
            ctx.session.added.connect(self._on_added)
        self.refresh()

    def _build_insights(self) -> None:
        go = self.ctx.navigate.emit

        def card(row: QHBoxLayout, title: str, chart: QWidget, hint: str = "",
                 stretch: int = 1) -> Slot:
            box = Card(title, hint, parent=self)
            slot = Slot(chart, go, box)
            box.grid.addWidget(slot, 2, 0, 1, 2)
            box.grid.setRowStretch(3, 1)
            row.addWidget(box, stretch)
            return slot

        def line() -> QHBoxLayout:
            row = QHBoxLayout()
            row.setSpacing(14)
            self.body.addLayout(row)
            return row

        row = line()
        self.calendar = Heatmap(self)
        card(row, "使用日历（最近 90 天）", self.calendar, stretch=0)
        self.hours = Bars(150, every=3, values=False, parent=self)
        self.hours_slot = card(row, "活跃时段", self.hours, "一天里几点说得多（按句数）。")
        row = line()
        self.worlds = RankBars(parent=self)
        self.worlds_slot = card(row, "常去的世界", self.worlds, "在哪些 VRChat 世界里聊得最多。")
        self.people = RankBars(parent=self)
        self.people_slot = card(row, "常聊的人", self.people, "扬声器通道里起过名字的声音。")
        row = line()
        self.mine = RankBars(5, parent=self)
        self.mine_slot = card(row, "我说的语言", self.mine, "按文字种类粗分，拉丁字母都算英语。")
        self.heard = RankBars(5, parent=self)
        self.heard_slot = card(row, "听到的语言", self.heard, "扬声器通道里别人说的话。")
        self._loading = False
        self.insights_ready.connect(self._show_insights)

    def _load_insights(self) -> None:
        journal = getattr(self.ctx.engine, "journal", None)
        if journal is None:
            self._show_insights(None)
            return
        if self._loading:
            return
        self._loading = True

        def work() -> None:
            try:
                found = collect(journal.store)
            except Exception as exc:            # noqa: BLE001 - 库坏了其余统计照样看
                log.info("读取会话历史统计失败：%s", exc)
                found = None
            try:
                self.insights_ready.emit(found)
            except RuntimeError:                # 页面已经销毁（换语言重建界面）
                pass

        threading.Thread(target=work, name="stats-insights", daemon=True).start()

    def _show_insights(self, found: dict | None) -> None:
        self._loading = False
        data = found or {}
        s = self.ctx.settings

        def blank(slot: Slot, otherwise: str, *needs: tuple[bool, str, str, str]) -> None:
            """第一个没开的功能决定提示和按钮；都开了就说还没数据。"""
            off = (s.history_enabled, "暂无数据。开启会话记录后才有。", "去开启记录",
                   "history/setup")
            for on, text, button, target in (off, *needs):
                if not on:
                    slot.show_empty(tr(text), tr(button), target)
                    return
            slot.show_empty(tr(otherwise))

        speaker = (s.speaker_enabled, "暂无数据。到「扬声器通道」页开启扬声器识别。",
                   "去开启", "speaker/enable")
        voice_id = (s.speaker_id_enabled, "暂无数据。到「扬声器通道」页开启说话人识别。",
                    "去开启", "speaker/voice_id")
        roster = (s.vrchat_roster_enabled,
                  "暂无数据。到「会话历史 → 记录设置」开启「读取 VRChat 房间名单」。",
                  "去开启", "history/setup")

        def fill(slot: Slot, chart, rows: list, otherwise: str, *needs) -> None:
            chart.set_data(rows)
            if rows:                            # 现在关了开关，以前记下的照样显示
                slot.show_chart()
            else:
                blank(slot, otherwise, *needs)

        hours = data.get("hours") or []
        fill(self.hours_slot, self.hours,
             [(str(h), n) for h, n in enumerate(hours)] if any(hours) else [], NO_DATA)
        fill(self.worlds_slot, self.worlds,
             [(name, n, tr("{n} 句 · {s} 场", n=n, s=count))
              for name, n, count in data.get("worlds") or []],
             "进过世界并说过话后就有了。", roster)
        fill(self.people_slot, self.people,
             [(name, n, tr("{n} 句", n=n)) for name, n in data.get("people") or []],
             "在会话历史里给声音起个名字，就会出现在这里。", speaker, voice_id)

        def langs(counts: dict) -> list:
            total = sum(counts.values()) or 1
            ranked = sorted(counts.items(), key=lambda kv: -kv[1])[:5]
            return [(tr(LANG_LABELS.get(code, code)), n, f"{n * 100 / total:.0f}%")
                    for code, n in ranked]

        fill(self.mine_slot, self.mine, langs(data.get("mine") or {}), NO_DATA)
        fill(self.heard_slot, self.heard, langs(data.get("heard") or {}), NO_DATA, speaker)

    def _show_trend(self) -> None:
        index = max(0, self.trend.checkedId())
        key = TRENDS[index][0]
        formats = (lambda v: str(int(v)), lambda v: str(int(v)),
                   lambda v: f"{v / 60:.0f}m" if v >= 60 else f"{v:.0f}s")
        self.days.set_data([(day[5:], n) for day, n in self._summary.get(key) or []],
                           formats[index])

    def _on_theme(self, _tokens: Tokens) -> None:
        for chart in (self.days, self.langs, self.donut, self.channel_bars, self.calendar,
                      self.hours, self.worlds, self.people, self.mine, self.heard):
            chart.update()

    def _on_added(self, _item: dict) -> None:
        if self.isVisible():
            self.refresh()

    def refresh(self) -> None:
        engine = self.ctx.engine
        if engine is None:
            return
        try:
            summary = engine.stats.summary()
        except Exception as exc:                # noqa: BLE001 - 统计页崩了不该连累其他页
            log.info("读取统计失败：%s", exc)
            return
        c = self.cards
        c["sentences"].setText(fmt_int(summary["sentences"]))
        c["chars_target"].setText(fmt_int(summary["chars_target"]))
        c["recording"].setText(fmt_dur(summary["recording_seconds"]))
        c["active_days"].setText(fmt_int(summary["active_days"]))
        c["avg_stt"].setText(fmt_ms(summary["avg_stt_ms"]))
        c["avg_translate"].setText(fmt_ms(summary["avg_translate_ms"]))
        c["guard_rejected"].setText(fmt_int(summary["guard_rejected"]))
        c["sessions"].setText(fmt_int(summary["sessions"]))
        self._summary = summary
        self._show_trend()
        self.calendar.set_data(summary.get("calendar") or [])
        self.langs.set_data(summary["by_target"])
        channels = summary.get("channels") or {}
        self.donut.set_data(channels)
        self.channel_bars.set_data(channels)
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
        self.misc.setText("   ·   ".join(parts))

    def on_shown(self) -> None:
        self.refresh()
        self._load_insights()
