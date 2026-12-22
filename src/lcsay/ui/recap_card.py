"""把一段时间的聊天回顾画成一张竖图（宽 1080，高度跟着内容走），用来存图或贴给朋友。"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen

from .. import fonts
from ..i18n import tr
from ..pet_brain import Pose
from ..recap import Recap
from ..settings import LANG_LABELS
from ..ui_common import _mix
from .pet.art import draw as draw_mascot
from .theme import Tokens
from .widgets.chatbox import BUBBLE_BG, BUBBLE_EDGE
from .widgets.chatbox import TEXT as BUBBLE_TEXT

WIDTH = 1080
MARGIN = 64
GAP = 28
PAD = 36
#: 先画在这么高的画布上，画完按实际内容裁
_CANVAS_H = 3000
SITE = "lcsay.lamacoco.live"

_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
_CENTER = Qt.AlignmentFlag.AlignCenter


def _font(px: int, bold: bool = False) -> QFont:
    made = QFont()
    made.setFamilies(list(fonts.families()))
    made.setPixelSize(px)
    made.setWeight(QFont.Weight.Bold if bold else QFont.Weight.Normal)
    return made


def title_of(recap: Recap) -> str:
    if recap.span == "month":
        return tr("{when} 回顾", when=recap.last[:7])
    if recap.span == "year":
        return tr("{when} 回顾", when=recap.last[:4])
    return tr("全部回顾")


class _Sheet:
    def __init__(self, painter: QPainter, tokens: Tokens) -> None:
        self.p, self.t = painter, tokens
        self.y = float(MARGIN)

    # ---------- 小零件 ----------
    def text(self, rect: QRectF, text: str, px: int, color: str, bold: bool = False,
             align: Qt.AlignmentFlag = _LEFT, shrink: bool = True) -> float:
        """画一行字，太长就用更小的字号（`shrink`），再长就省略。返回用掉的宽度。"""
        font = _font(px, bold)
        while shrink and px > 18 and QFontMetricsF(font).horizontalAdvance(text) > rect.width():
            px -= 2
            font = _font(px, bold)
        metrics = QFontMetricsF(font)
        shown = metrics.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        self.p.setFont(font)
        self.p.setPen(QColor(color))
        self.p.drawText(rect, int(align), shown)
        return metrics.horizontalAdvance(shown)

    def panel(self, rect: QRectF) -> None:
        self.p.setPen(Qt.PenStyle.NoPen)
        self.p.setBrush(QColor(self.t.surface))
        self.p.drawRoundedRect(rect, 24, 24)

    # ---------- 各段 ----------
    def header(self, recap: Recap) -> None:
        t, wide = self.t, WIDTH - 2 * MARGIN
        draw_mascot(self.p, QRectF(WIDTH - MARGIN - 250, self.y - 14, 250, 290),
                    Pose(eyes="happy", blush=True, lean=4.0))
        self.text(QRectF(MARGIN, self.y, wide - 270, 70), title_of(recap), 54, t.text, True)
        self.text(QRectF(MARGIN, self.y + 74, wide - 270, 34),
                  f"{recap.first} ~ {recap.last}", 26, t.dim)
        self.text(QRectF(MARGIN, self.y + 136, wide - 270, 36), tr("我说了"), 28, t.dim)
        number = f"{recap.said:,}"
        used = self.text(QRectF(MARGIN - 4, self.y + 164, wide - 360, 130), number, 120,
                         t.accent_text, True)
        self.text(QRectF(MARGIN + used + 14, self.y + 220, 160, 60),
                  tr("{n} 句", n="").strip(), 40, t.text, True)
        self.text(QRectF(MARGIN, self.y + 300, wide, 36),
                  tr("约 {chars} 字 · 聊了 {days} 天 · {n} 场会话", chars=f"{recap.chars:,}",
                     days=recap.days, n=recap.sessions), 27, t.dim)
        self.y += 336 + GAP

    def tiles(self, recap: Recap) -> None:
        cells = [(tr("听别人说了"), tr("{n} 句", n=f"{recap.heard:,}"), "")]
        if recap.world_count:
            cells.append((tr("去过的世界"), f"{recap.world_count:,}", ""))
        cells.append((tr("聊得最多的一天"), tr("{n} 句", n=f"{recap.best_day_lines:,}"),
                      recap.best_day[5:]))
        width = (WIDTH - 2 * MARGIN - GAP * (len(cells) - 1)) / len(cells)
        for index, (label, value, note) in enumerate(cells):
            box = QRectF(MARGIN + index * (width + GAP), self.y, width, 148)
            self.panel(box)
            inner = box.adjusted(28, 0, -28, 0)
            self.text(QRectF(inner.x(), box.y() + 24, inner.width(), 30), label, 24, self.t.dim)
            room = inner.width() - (96 if note else 0)
            self.text(QRectF(inner.x(), box.y() + 66, room, 56), value, 46, self.t.text, True)
            if note:
                self.text(QRectF(inner.x(), box.y() + 80, inner.width(), 36), note, 24,
                          self.t.dim, align=_RIGHT)
        self.y += 148 + GAP

    def hours(self, recap: Recap) -> None:
        t = self.t
        box = QRectF(MARGIN, self.y, WIDTH - 2 * MARGIN, 330)
        self.panel(box)
        inner = box.adjusted(PAD, 0, -PAD, 0)
        peak_hour, peak = recap.peak_hour, max(recap.hours) or 1
        self.text(QRectF(inner.x(), box.y() + 26, inner.width(), 40),
                  tr("最常聊天的时间：{h}:00 ~ {end}:00", h=peak_hour, end=peak_hour + 1),
                  30, t.text, True)
        base, tall = box.bottom() - 58, 180.0
        step = inner.width() / 24
        for hour, count in enumerate(recap.hours):
            if count:
                height = max(5.0, tall * count / peak)
                bar = QRectF(inner.x() + hour * step + 5, base - height, step - 10, height)
                path = QPainterPath()              # 只有顶上是圆角，底边贴着横轴
                path.setFillRule(Qt.FillRule.WindingFill)
                path.addRoundedRect(bar, 5, 5)
                path.addRect(bar.adjusted(0, min(6.0, height / 2), 0, 0))
                self.p.setPen(Qt.PenStyle.NoPen)
                self.p.setBrush(QColor(t.accent if hour == peak_hour
                                       else _mix(t.accent, t.surface, 0.55)))
                self.p.drawPath(path)
            if hour % 6 == 0 or hour == 23:
                self.text(QRectF(inner.x() + hour * step - 20, base + 10, step + 40, 30),
                          str(hour), 22, t.dim, align=_CENTER)
        self.p.fillRect(QRectF(inner.x(), base, inner.width(), 2), QColor(t.border))
        self.y += 330 + GAP

    def ranks(self, blocks: list[tuple[str, list[tuple[str, int]], str]]) -> None:
        """并排一两块排行：(标题, [(名字, 数)], `%` = 写占比，空 = 写句数)。"""
        blocks = [block for block in blocks if block[1]]
        if not blocks:
            return
        t, row_h = self.t, 58
        width = (WIDTH - 2 * MARGIN - GAP * (len(blocks) - 1)) / len(blocks)
        height = 96 + row_h * max(len(rows) for _t, rows, _u in blocks) + 12
        for index, (title, rows, unit) in enumerate(blocks):
            box = QRectF(MARGIN + index * (width + GAP), self.y, width, height)
            self.panel(box)
            inner = box.adjusted(PAD, 0, -PAD, 0)
            self.text(QRectF(inner.x(), box.y() + 26, inner.width(), 40), title, 30, t.text, True)
            peak = max(n for _name, n in rows) or 1
            total = sum(n for _name, n in rows) or 1
            for i, (name, count) in enumerate(rows):
                y = box.y() + 84 + i * row_h
                note = (f"{count * 100 / total:.0f}%" if unit == "%"
                        else tr("{n} 句", n=f"{count:,}"))
                used = self.text(QRectF(inner.right() - 150, y, 150, 32), note, 24, t.dim,
                                 align=_RIGHT)
                self.text(QRectF(inner.x(), y, inner.width() - used - 20, 32), name, 24, t.text,
                          shrink=False)
                self.p.setPen(Qt.PenStyle.NoPen)
                self.p.setBrush(QColor(t.track))
                self.p.drawRoundedRect(QRectF(inner.x(), y + 36, inner.width(), 8), 4, 4)
                self.p.setBrush(QColor(t.accent))
                self.p.drawRoundedRect(
                    QRectF(inner.x(), y + 36, max(8.0, inner.width() * count / peak), 8), 4, 4)
        self.y += height + GAP

    def phrase(self, recap: Recap) -> None:
        """画成 VRChat 气泡的样子：深色圆角、白字。"""
        box = QRectF(MARGIN, self.y, WIDTH - 2 * MARGIN, 176)
        self.panel(box)
        inner = box.adjusted(PAD, 0, -PAD, 0)
        self.text(QRectF(inner.x(), box.y() + 24, inner.width() - 160, 36),
                  tr("我说得最多的一句"), 30, self.t.text, True)
        self.text(QRectF(inner.right() - 160, box.y() + 24, 160, 36),
                  tr("{n} 次", n=f"{recap.phrase_count:,}"), 26, self.t.dim, align=_RIGHT)
        words = QFontMetricsF(_font(34)).horizontalAdvance(recap.phrase)
        bubble = QRectF(inner.x(), box.y() + 80, min(inner.width(), words + 64), 68)
        self.p.setPen(QPen(BUBBLE_EDGE, 2))
        self.p.setBrush(QColor(BUBBLE_BG))
        self.p.drawRoundedRect(bubble, 22, 22)
        self.text(bubble.adjusted(30, 0, -30, 0), recap.phrase, 34, QColor(BUBBLE_TEXT).name(),
                  align=_CENTER)
        self.y += 176 + GAP

    def footer(self) -> None:
        line = QRectF(MARGIN, self.y + 2, WIDTH - 2 * MARGIN, 40)
        used = self.text(line, "LCSAY", 28, self.t.text, True)
        self.text(line.adjusted(used + 16, 0, 0, 0), tr("实时语音翻译"), 24, self.t.dim)
        self.text(line, SITE, 24, self.t.dim, align=_RIGHT)
        self.y += 40 + MARGIN - 18


def render(recap: Recap, tokens: Tokens, *, worlds: bool = True, phrase: bool = True,
           people: bool = False) -> QImage:
    """三个开关对应图上会露出名字或原话的三块。"""
    image = QImage(WIDTH, _CANVAS_H, QImage.Format.Format_RGB32)
    image.fill(QColor(tokens.bg))
    painter = QPainter(image)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing
                           | QPainter.RenderHint.TextAntialiasing)
    sheet = _Sheet(painter, tokens)
    sheet.header(recap)
    sheet.tiles(recap)
    sheet.hours(recap)
    langs = [(tr(LANG_LABELS.get(code, code)), n) for code, n in recap.heard_langs]
    blocks = [(tr("常去的世界"), list(recap.worlds) if worlds else [], ""),
              (tr("听到的语言"), langs, "%")]
    if people and recap.people:
        if len([b for b in blocks if b[1]]) == 2:
            sheet.ranks(blocks)
            blocks = []
        blocks.append((tr("常聊的人"), list(recap.people), ""))
    sheet.ranks(blocks)
    if phrase and recap.phrase:
        sheet.phrase(recap)
    sheet.footer()
    painter.end()
    return image.copy(0, 0, WIDTH, min(_CANVAS_H, round(sheet.y)))
