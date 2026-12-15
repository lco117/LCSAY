"""会话分析的两个窗口：说话占比与时间线；声纹图与样本质量。"""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ... import history_analysis as analysis
from ...i18n import tr
from .. import icons
from ..speaker_names import ME_COLOR, UNKNOWN_COLOR, person_color, person_name
from ..theme import current_tokens
from .hub import Hub

Key = tuple[str, int]


def clock_text(seconds: float) -> str:
    seconds = max(0, round(seconds))
    hours, rest = divmod(seconds, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


class Names:
    """把 (kind, id) 变成称呼和颜色。"""

    def __init__(self, hub: Hub) -> None:
        store = hub.store
        self.people = {p["id"]: p for p in (store.people() if store is not None else [])
                       if p["number"]}

    def label(self, key: Key) -> str:
        kind, pid = key
        if kind == "me":
            return tr("我")
        person = self.people.get(pid)
        if kind == "person" and person is not None:
            return person_name(person["name"], person["number"])
        return tr("未标记")

    def color(self, key: Key) -> str:
        kind, pid = key
        if kind == "me":
            return ME_COLOR
        person = self.people.get(pid)
        return person_color(person["number"]) if kind == "person" and person else UNKNOWN_COLOR


# ---------------------------------------------------------------- 说话占比与时间线
class ShareBar(QWidget):
    """一条横向堆叠条：每人一段，长度是说话时长的占比。"""

    def __init__(self, shares: list[analysis.Share], names: Names,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.shares, self.names = shares, names
        self.setFixedHeight(18)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(current_tokens().track))
        painter.drawRoundedRect(QRectF(self.rect()), 9, 9)
        painter.setClipRect(QRectF(self.rect()))
        x = 0.0
        for share in self.shares:
            width = self.width() * share.fraction
            painter.setBrush(QColor(self.names.color(share.key)))
            painter.drawRect(QRectF(x, 0, max(0.0, width - 1), self.height()))
            x += width
        painter.end()


class TimelineWidget(QWidget):
    """每人一条泳道，说话的时段画成块；点一块跳到那一句。"""

    line_clicked = Signal(int)
    LANE_H, LEFT, TOP, AXIS_H = 26, 86, 6, 22

    def __init__(self, blocks: list[analysis.Block], total: float, order: list[Key],
                 names: Names, texts: dict[int, str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.blocks, self.total, self.order = blocks, max(total, 1.0), order
        self.names, self.texts = names, texts
        self._hover: int | None = None
        self.setMouseTracking(True)
        self.setMinimumWidth(420)
        self.setFixedHeight(self.TOP + self.LANE_H * max(1, len(order)) + self.AXIS_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def _rect(self, block: analysis.Block) -> QRectF:
        span = self.width() - self.LEFT - 8
        lane = self.order.index(block.key)
        x = self.LEFT + span * block.start / self.total
        width = max(3.0, span * block.length / self.total)
        return QRectF(x, self.TOP + lane * self.LANE_H + 3, width, self.LANE_H - 6)

    def _at(self, point: QPointF) -> int | None:
        for index in range(len(self.blocks) - 1, -1, -1):
            if self._rect(self.blocks[index]).adjusted(-1, -2, 1, 2).contains(point):
                return index
        return None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        index = self._at(event.position())
        if index != self._hover:
            self._hover = index
            self.setCursor(Qt.CursorShape.PointingHandCursor if index is not None
                           else Qt.CursorShape.ArrowCursor)
            if index is None:
                self.setToolTip("")
            else:
                block = self.blocks[index]
                text = self.texts.get(block.line, "")
                text = text if len(text) <= 60 else text[:60] + "…"
                self.setToolTip(f"{self.names.label(block.key)} · {clock_text(block.start)} · "
                                f"{block.length:.1f} s\n{text}")
            self.update()

    def leaveEvent(self, event) -> None:
        self._hover = None
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        index = self._at(event.position())
        if event.button() == Qt.MouseButton.LeftButton and index is not None:
            self.line_clicked.emit(self.blocks[index].line)

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        small = QFont(self.font())
        small.setPixelSize(12)
        painter.setFont(small)
        for lane, key in enumerate(self.order):
            top = self.TOP + lane * self.LANE_H
            painter.setPen(Qt.PenStyle.NoPen)
            if lane % 2 == 0:
                faint = QColor(t.track)
                faint.setAlpha(60)
                painter.setBrush(faint)
                painter.drawRect(QRectF(0, top, self.width(), self.LANE_H))
            painter.setPen(QColor(self.names.color(key)))
            painter.drawText(QRectF(4, top, self.LEFT - 10, self.LANE_H),
                             int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                             painter.fontMetrics().elidedText(
                                 self.names.label(key), Qt.TextElideMode.ElideRight,
                                 self.LEFT - 12))
        painter.setPen(Qt.PenStyle.NoPen)
        for index, block in enumerate(self.blocks):
            color = QColor(self.names.color(block.key))
            color.setAlpha(255 if index == self._hover else 200)
            painter.setBrush(color)
            painter.drawRoundedRect(self._rect(block), 2, 2)
        base = self.TOP + self.LANE_H * len(self.order)
        painter.setPen(QPen(QColor(t.dim), 1))
        span = self.width() - self.LEFT - 8
        painter.drawLine(self.LEFT, base + 2, self.LEFT + span, base + 2)
        ticks = 6
        for i in range(ticks + 1):
            x = self.LEFT + span * i / ticks
            painter.drawLine(int(x), base + 2, int(x), base + 6)
            align = (Qt.AlignmentFlag.AlignLeft if i == 0 else
                     Qt.AlignmentFlag.AlignRight if i == ticks else
                     Qt.AlignmentFlag.AlignHCenter)
            painter.drawText(QRectF(x - 40, base + 6, 80, 14), int(align),
                             clock_text(self.total * i / ticks))
        painter.end()


class TalkDialog(QDialog):
    """说话占比与时间线。点时间线上的块 = 关掉窗口、跳到聊天里那一句。"""

    jump = Signal(int)

    def __init__(self, hub: Hub, sid: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("说话占比与时间线"))
        self.resize(860, 480)
        store = hub.store
        column = QVBoxLayout(self)
        column.setSpacing(10)
        lines = store.lines(sid) if store is not None else []
        names = Names(hub)
        shown = names.people
        shares = analysis.talk_shares(lines, shown)
        blocks, total = analysis.timeline(lines, shown)
        if not shares or total <= 0:
            empty = QLabel(tr("这场会话里还没有可以分析的说话"), self)
            empty.setProperty("role", "dim")
            column.addWidget(empty)
            return
        everyone = sum(s.seconds for s in shares)
        head = QLabel(tr("全场共 {n} 人说话，合计 {t}", n=len(shares), t=clock_text(everyone)), self)  # noqa: E501
        head.setProperty("role", "h3")
        column.addWidget(head)
        column.addWidget(ShareBar(shares, names, self))
        for share in shares:
            row = QHBoxLayout()
            dot = QLabel("●", self)
            dot.setStyleSheet(f"color: {names.color(share.key)}; background: transparent;")
            row.addWidget(dot)
            row.addWidget(QLabel(names.label(share.key), self), 1)
            detail = QLabel(tr("{p}% · {t} · {n} 句", p=round(share.fraction * 100),
                               t=clock_text(share.seconds), n=share.lines), self)
            detail.setProperty("role", "dim")
            row.addWidget(detail)
            column.addLayout(row)
        crosstalk = analysis.overlaps(blocks)
        if crosstalk >= 1.0:
            note = QLabel(tr("几个人同时在说的时间约 {t}（抢话、插话）", t=clock_text(crosstalk)), self)  # noqa: E501
            note.setProperty("role", "dim")
            column.addWidget(note)
        title = QLabel(tr("时间线（点一块跳到那一句）"), self)
        title.setProperty("role", "h3")
        column.addWidget(title)
        texts = {x["id"]: x["src"] for x in lines}
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        view = TimelineWidget(blocks, total, [s.key for s in shares], names, texts, scroll)
        view.line_clicked.connect(self._picked)
        scroll.setWidget(view)
        column.addWidget(scroll, 1)

    def _picked(self, line: int) -> None:
        self.jump.emit(line)
        self.accept()


# ---------------------------------------------------------------- 声纹图与样本质量
class MapPoint:
    def __init__(self, pos: QPointF, person: int, kind: str,
                 info: analysis.PrintInfo | None = None):
        self.pos, self.person, self.kind, self.info = pos, person, kind, info


class VoiceMap(QWidget):
    """每个人的声纹压成平面上的点：音色近的靠在一起。"""

    play_print = Signal(object)         # PrintInfo
    play_person = Signal(int)
    HIT = 11.0

    def __init__(self, voice_map: dict[int, analysis.Voice], names: Names,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.voice_map, self.names = voice_map, names
        self.centers_only = False
        self._hover: MapPoint | None = None
        self.setMouseTracking(True)
        self.setMinimumSize(420, 320)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._layout()

    def _layout(self) -> None:
        """算每个点在 [-1, 1] 里的位置（缩放到控件大小在 paint 里做）。"""
        rows: list[tuple[int, str, analysis.PrintInfo | None, np.ndarray]] = []
        for person, voice in self.voice_map.items():
            for info, vec in zip(voice.prints, voice.vectors, strict=True):
                rows.append((person, "print", info, vec))
            rows.append((person, "center", None, voice.centroid))
        self.raw: list[tuple[int, str, analysis.PrintInfo | None]] = [(p, k, i) for p, k, i, _v
                                                                      in rows]
        flat = analysis.project_2d(np.stack([v for *_x, v in rows])) if rows else np.zeros((0, 2))
        scale = float(np.abs(flat).max()) if flat.size else 1.0
        self.unit = flat / (scale or 1.0)

    def _screen(self, unit: np.ndarray) -> QPointF:
        pad = 34.0
        w, h = self.width() - 2 * pad, self.height() - 2 * pad
        return QPointF(pad + (unit[0] + 1) / 2 * w, pad + (1 - (unit[1] + 1) / 2) * h)

    def _points(self) -> list[MapPoint]:
        out = []
        for (person, kind, info), unit in zip(self.raw, self.unit, strict=True):
            if kind == "print" and self.centers_only:
                continue
            out.append(MapPoint(self._screen(unit), person, kind, info))
        return out

    def _near(self, pos: QPointF) -> MapPoint | None:
        best, gap = None, self.HIT
        for point in self._points():
            distance = ((point.pos.x() - pos.x()) ** 2 + (point.pos.y() - pos.y()) ** 2) ** 0.5
            # 中心点画得大，同样的距离里优先选它
            if distance < gap or (point.kind == "center" and distance < gap + 4):
                best, gap = point, distance
        return best

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        point = self._near(event.position())
        if point is not self._hover:
            self._hover = point
            self.setCursor(Qt.CursorShape.PointingHandCursor if point
                           else Qt.CursorShape.ArrowCursor)
            self.setToolTip(self._tip(point) if point else "")
            self.update()

    def _tip(self, point: MapPoint) -> str:
        who = self.names.label(("person", point.person))
        if point.kind == "center":
            near = analysis.nearest(self.voice_map, point.person)
            text = tr("{who}（中心）· {n} 条样本", who=who,
                      n=len(self.voice_map[point.person].prints))
            if near is not None:
                other = self.names.label(("person", near[0]))
                text += "\n" + tr("音色最像 {other}（相似度 {s}）", other=other,
                                  s=f"{near[1]:.2f}")
            return text + "\n" + tr("点一下试听")
        info = point.info
        assert info is not None
        text = tr("{who} · 样本 {sec} 秒 · 与本人其余样本相似度 {s}", who=who,
                  sec=f"{info.seconds:.1f}", s=f"{info.similarity:.2f}")
        if info.flags:
            text += "\n" + tr("可疑：") + "、".join(
                tr("太短") if f == "short" else tr("可能混进了别人或噪声") for f in info.flags)
        return text + ("\n" + tr("点一下试听") if info.audio else "")

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        point = self._near(event.position())
        if event.button() != Qt.MouseButton.LeftButton or point is None:
            return
        if point.kind == "center":
            self.play_person.emit(point.person)
        elif point.info is not None and point.info.audio:
            self.play_print.emit(point.info)

    def leaveEvent(self, event) -> None:
        self._hover = None
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(t.line), 1, Qt.PenStyle.DashLine))
        painter.drawLine(34, self.height() // 2, self.width() - 34, self.height() // 2)
        painter.drawLine(self.width() // 2, 34, self.width() // 2, self.height() - 34)
        font = QFont(self.font())
        font.setPixelSize(12)
        painter.setFont(font)
        for point in self._points():
            color = QColor(self.names.color(("person", point.person)))
            hot = point is self._hover
            if point.kind == "print":
                color.setAlpha(230 if hot else 140)
                painter.setPen(QPen(QColor(t.warn), 2) if point.info and point.info.flags
                               else Qt.PenStyle.NoPen)
                painter.setBrush(color)
                radius = 6.0 if hot else 4.5
                painter.drawEllipse(point.pos, radius, radius)
            else:
                painter.setPen(QPen(QColor(t.text), 2))
                painter.setBrush(color)
                radius = 11.0 if hot else 9.0
                painter.drawEllipse(point.pos, radius, radius)
                painter.setPen(QColor(t.text))
                painter.drawText(QRectF(point.pos.x() - 60, point.pos.y() + 10, 120, 16),
                                 int(Qt.AlignmentFlag.AlignHCenter),
                                 self.names.label(("person", point.person)))
        painter.end()


class SampleRow(QFrame):
    def __init__(self, hub: Hub, info: analysis.PrintInfo, label: str, on_delete,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 2, 4, 2)
        play = QToolButton(self)
        play.setAutoRaise(True)
        play.setIcon(icons.icon("play", current_tokens().dim, 16))
        play.setToolTip(tr("试听"))
        play.setEnabled(bool(info.audio))
        play.clicked.connect(lambda: hub.play_file(info.audio, label, ("print", info.id)))
        row.addWidget(play)
        source = tr("手动标记") if info.source == "manual" else tr("自动收集")
        text = QLabel(tr("{sec} 秒 · {source} · 相似度 {s}", sec=f"{info.seconds:.1f}",
                         source=source, s=f"{info.similarity:.2f}"), self)
        row.addWidget(text, 1)
        for flag in info.flags:
            chip = QLabel(tr("太短") if flag == "short" else tr("可疑：可能混进了别人"), self)
            chip.setStyleSheet(f"color: {current_tokens().warn}; background: transparent;")
            row.addWidget(chip)
        drop = QToolButton(self)
        drop.setAutoRaise(True)
        drop.setText("✕")
        drop.setToolTip(tr("移除这条样本"))
        drop.clicked.connect(lambda: on_delete(info.id))
        row.addWidget(drop)


class VoiceDialog(QDialog):
    """声纹图（谁和谁音色近）+ 样本质量（哪些样本太短、混进了别人）。"""

    def __init__(self, hub: Hub, sid: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub, self.sid = hub, sid
        self.setWindowTitle(tr("声纹图与样本"))
        self.resize(900, 600)
        column = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        column.addWidget(self.tabs, 1)
        self.scope = QCheckBox(tr("只看本场出现的人"), self)
        self.scope.setVisible(bool(sid))
        self.scope.setChecked(bool(sid))
        self.scope.toggled.connect(lambda _on: self.reload())
        column.addWidget(self.scope)
        self.reload()

    def _voices(self) -> dict[int, analysis.Voice]:
        store = self.hub.store
        if store is None:
            return {}
        everyone = analysis.voices(store.prints())
        keep = {p["id"] for p in store.people() if p["number"]}
        if self.scope.isChecked() and self.sid:
            keep &= {p["id"] for p in store.session_people(self.sid)}
        return {pid: v for pid, v in everyone.items() if pid in keep}

    def reload(self) -> None:
        while self.tabs.count():
            page = self.tabs.widget(0)
            self.tabs.removeTab(0)
            if page is not None:
                page.deleteLater()
        voice_map = self._voices()
        names = Names(self.hub)
        self.tabs.addTab(self._map_tab(voice_map, names), tr("声纹图"))
        self.tabs.addTab(self._samples_tab(voice_map, names), tr("样本质量"))

    # ---- 图 ----
    def _map_tab(self, voice_map, names: Names) -> QWidget:
        page = QWidget(self)
        column = QVBoxLayout(page)
        if len(voice_map) < 2:
            hint = QLabel(tr("至少要有两个人有声纹样本才画得出图。"), page)
            hint.setProperty("role", "dim")
            column.addWidget(hint)
            column.addStretch(1)
            return page
        hint = QLabel(tr("每个人的声纹压成平面上的点：靠得近 = 音色像；大圆是这个人的中心，小点是每条样本，黄边的小点是可疑样本。鼠标放上去看详情，点一下试听。"), page)  # noqa: E501
        hint.setProperty("role", "dim")
        hint.setWordWrap(True)
        column.addWidget(hint)
        view = VoiceMap(voice_map, names, page)
        view.play_print.connect(lambda info: self.hub.play_file(
            info.audio, names.label(("person", info.person)), ("print", info.id)))
        view.play_person.connect(lambda pid: self.hub.play_person(
            pid, names.label(("person", pid))))
        column.addWidget(view, 1)
        only = QCheckBox(tr("只显示每个人的中心"), page)

        def toggle(on: bool) -> None:
            view.centers_only = on
            view.update()

        only.toggled.connect(toggle)
        column.addWidget(only)
        return page

    # ---- 样本 ----
    def _samples_tab(self, voice_map, names: Names) -> QWidget:
        page = QWidget(self)
        column = QVBoxLayout(page)
        suspects = [i for v in voice_map.values() for i in v.prints if i.flags]
        top = QHBoxLayout()
        summary = QLabel(tr("共 {n} 个人、{k} 条样本，其中 {m} 条可疑",
                            n=len(voice_map), k=sum(len(v.prints) for v in voice_map.values()),
                            m=len(suspects)), page)
        top.addWidget(summary, 1)
        clean = QPushButton(tr("移除所有可疑样本…"), page)
        clean.setEnabled(bool(suspects))
        clean.clicked.connect(lambda: self._drop_many([i.id for i in suspects]))
        top.addWidget(clean)
        column.addLayout(top)
        scroll = QScrollArea(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget(scroll)         # 行不换行：用普通容器，行多了才会滚而不是被压扁
        body = QVBoxLayout(inner)
        body.setContentsMargins(0, 0, 8, 0)
        for person, voice in sorted(voice_map.items(), key=lambda kv: -len(kv[1].prints)):
            label = names.label(("person", person))
            seconds = sum(i.seconds for i in voice.prints)
            head = QLabel(tr("{who} · {n} 条 · 共 {sec} 秒", who=label, n=len(voice.prints),
                             sec=f"{seconds:.0f}"), inner)
            head.setProperty("role", "h3")
            head.setStyleSheet(f"color: {names.color(('person', person))};")
            body.addWidget(head)
            if len(voice.prints) < 3:
                few = QLabel(tr("样本很少，认人会不太稳；多在扬声器里听他说几句或手动标几句。"), inner)  # noqa: E501
                few.setProperty("role", "dim")
                few.setWordWrap(True)
                body.addWidget(few)
            for info in sorted(voice.prints, key=lambda i: i.similarity):
                body.addWidget(SampleRow(self.hub, info, label, self._drop_one, inner))
        body.addStretch(1)
        scroll.setWidget(inner)
        column.addWidget(scroll, 1)
        return page

    def _drop_one(self, print_id: int) -> None:
        store = self.hub.store
        if store is not None:
            store.delete_print(print_id)
            self.hub.changed.emit()
        self.reload()

    def _drop_many(self, ids: list[int]) -> None:
        if not ids:
            return
        answer = QMessageBox.question(
            self, tr("移除可疑样本"),
            tr("移除 {n} 条可疑样本？它们不会再参与认人（原句子和录音不受影响）。", n=len(ids)))
        if answer != QMessageBox.StandardButton.Yes:
            return
        store = self.hub.store
        if store is not None:
            for print_id in ids:
                store.delete_print(print_id)
            self.hub.changed.emit()
            self.hub.ctx.flash(tr("已移除 {n} 条可疑样本", n=len(ids)))
        self.reload()

