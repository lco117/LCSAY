"""统计页：八张数字卡、最近 14 天、目标语言分布、分通道统计（环 + 横条）、杂项一行。

图表用 QPainter 自己画；
"""

from __future__ import annotations

import logging
import math

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...ui_common import CHANNEL_ROWS, _mix
from ..context import AppContext
from ..forms import Card
from ..theme import Tokens, current_tokens
from . import Page, PageSpec

log = logging.getLogger("ui.stats")

CARD_SPECS = (("sentences", "总句数"), ("chars_target", "总字数"),
              ("recording", "累计说话"), ("active_days", "使用天数"),
              ("avg_stt", "平均识别"), ("avg_translate", "平均翻译"),
              ("guard_rejected", "守卫拦截"), ("sessions", "会话数"))
NO_DATA = "还没有数据：说几句话就有了。"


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


def _font(px: int, bold: bool = False) -> QFont:
    font = QFont()
    font.setPixelSize(px)
    font.setWeight(QFont.Weight.Medium if bold else QFont.Weight.Normal)
    return font


class _Chart(QWidget):
    """所有图表的基类：数据变了只调 update()。"""

    def __init__(self, height: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(height)

    def _empty(self, painter: QPainter, text: str) -> None:
        painter.setPen(QColor(current_tokens().dim))
        painter.setFont(_font(13))
        painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), tr(text))


class DayBars(_Chart):
    """最近 14 天每天的句数。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(180, parent)
        self.data: list[tuple[str, int]] = []

    def set_data(self, data: list) -> None:
        self.data = [(str(day), int(count or 0)) for day, count in (data or [])]
        self.update()

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.data:
            self._empty(painter, NO_DATA)
            return
        width, height = self.width(), self.height()
        pad_l, pad_r, pad_t, pad_b = 8, 8, 16, 22
        plot_w = max(10, width - pad_l - pad_r)
        plot_h = max(10, height - pad_t - pad_b)
        peak = max([n for _, n in self.data] + [1])
        slot = plot_w / len(self.data)
        bar_w = max(6.0, slot * 0.55)
        base = pad_t + plot_h
        painter.setFont(_font(11))
        for i, (day, count) in enumerate(self.data):
            x = pad_l + slot * (i + 0.5)
            bar_h = plot_h * (count / peak) if count else 0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t.accent if count else t.alt))
            painter.drawRoundedRect(QRectF(x - bar_w / 2, base - max(bar_h, 3), bar_w,
                                           max(bar_h, 3)), 3, 3)
            painter.setPen(QColor(t.dim))
            if count:
                painter.drawText(QRectF(x - 30, base - bar_h - 16, 60, 14),
                                 int(Qt.AlignmentFlag.AlignCenter), str(count))
            if i % 2 == 0 or i == len(self.data) - 1:
                painter.drawText(QRectF(x - 30, base + 4, 60, 16),
                                 int(Qt.AlignmentFlag.AlignCenter), day[5:])
        painter.setPen(QPen(QColor(t.border), 1))
        painter.drawLine(pad_l, base, pad_l + plot_w, base)


class LangBars(_Chart):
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
            painter.setFont(_font(12, bold=True))
            painter.drawText(QRectF(4, y, label_w, 16),
                             int(Qt.AlignmentFlag.AlignVCenter), code.upper())
            bar_w = max(3.0, bar_max * (count / peak))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t.accent))
            painter.drawRoundedRect(QRectF(label_w, y + 1, bar_w, 14), 3, 3)
            painter.setPen(QColor(t.dim))
            painter.setFont(_font(12))
            painter.drawText(QRectF(label_w + bar_w + 8, y, 60, 16),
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
            painter.setFont(_font(13))
            painter.drawText(QRectF(0, center - 20, self.SIZE, 18),
                             int(Qt.AlignmentFlag.AlignCenter), tr("还没有数据"))
            painter.setFont(_font(12))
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
        painter.setFont(_font(26, bold=True))
        painter.drawText(QRectF(0, center - 30, self.SIZE, 32),
                         int(Qt.AlignmentFlag.AlignCenter), f"{total:,}")
        painter.setPen(QColor(t.dim))
        painter.setFont(_font(12))
        painter.drawText(QRectF(0, center + 4, self.SIZE, 18),
                         int(Qt.AlignmentFlag.AlignCenter), tr("总句数"))


class ChannelBars(_Chart):
    """每一路两条横条：平均识别 / 平均翻译耗时。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(200, parent)
        self.data: dict = {}

    @staticmethod
    def bar_origin() -> int:
        """横条从哪开始：左边要放得下当前语言里最长的行名（德语「翻译」是 Übersetzen）。"""
        metrics = QFontMetricsF(_font(11))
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
            painter.setFont(_font(13, bold=True))
            painter.drawText(QRectF(24, y, width, 16), int(Qt.AlignmentFlag.AlignVCenter),
                             tr(label))
            painter.setPen(QColor(t.dim))
            painter.setFont(_font(12))
            share_text = (tr("{n} 句 · {pct}%").format(n=count, pct=f"{share:.0f}")
                          if count else tr("0 句"))
            painter.drawText(QRectF(0, y, right.width(), 16),
                             int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                             share_text)
            for line, name, value, peak in (
                    (1, "识别", float(info.get("avg_stt_ms") or 0), peak_stt),
                    (2, "翻译", float(info.get("avg_translate_ms") or 0), peak_tr)):
                by = y + 24 + (line - 1) * (bar_h + 8)
                painter.setPen(QColor(t.dim))
                painter.setFont(_font(11))
                painter.drawText(QRectF(24, by - 4, bar_x - 24, bar_h + 8),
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
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        head = QHBoxLayout()
        title = QLabel(tr("统计"), self)
        title.setProperty("role", "h1")
        note = QLabel(tr("统计只记数字，不记任何文本内容。"), self)
        note.setProperty("role", "dim")
        head.addWidget(title)
        head.addSpacing(12)
        head.addWidget(note, 0, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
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
        self.days = DayBars(days_card)
        days_card.grid.addWidget(self.days, 2, 0, 1, 2)
        langs_card = Card("目标语言分布", parent=self)
        langs_card.setFixedWidth(340)
        self.langs = LangBars(langs_card)
        langs_card.grid.addWidget(self.langs, 2, 0, 1, 2)
        charts.addWidget(days_card, 1)
        charts.addWidget(langs_card)
        self.body.addLayout(charts)

        channels = Card("分通道统计",
                        "麦克风、扬声器通道、屏幕文字走的是三条链路，延迟不放在一起平均："
                        "麦克风一条慢与扬声器一条慢是两回事。左边的环是句数占比，"
                        "右边每一路各有两条横条，比的是这一路的平均识别 / 平均翻译耗时。",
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

    def _on_theme(self, _tokens: Tokens) -> None:
        for chart in (self.days, self.langs, self.donut, self.channel_bars):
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
        self.days.set_data(summary["recent_days"])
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
