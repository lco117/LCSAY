"""历史页几个视图共用的小控件与格式化。"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Sequence
from html import escape

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QLabel, QLayout, QSizePolicy, QToolButton, QWidget

from ...history_insights import script_lang
from ...i18n import tr
from .. import icons
from ..theme import current_tokens

icons.PATHS.setdefault("back", "M15 5l-7 7 7 7")
icons.PATHS.setdefault("stop", "M7 7h10v10H7z")
icons.PATHS.setdefault(
    "ear", "M6 8.5a6 6 0 0 1 12 0c0 3-3 3.8-3.6 6.4-.4 2.6-1.8 4.1-3.9 4.1"
           "A2.5 2.5 0 0 1 8 16.5M9.5 8.5a2.5 2.5 0 0 1 5 0c0 1.5-1.5 2-2 3")
icons.PATHS.setdefault("speaker_off", "M11 5 6 9H3v6h3l5 4zM16 9.5l5 5M21 9.5l-5 5")
icons.PATHS.setdefault(
    "people", "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM2.5 20a6.5 6.5 0 0 1 13 0"
              "M16 4.3a3.5 3.5 0 0 1 0 6.4M18 14.2a6.5 6.5 0 0 1 3.5 5.8")
icons.PATHS.setdefault("edit", "M4 20h4L19 9l-4-4L4 16zM14 6l4 4")
icons.PATHS.setdefault("more", "M5 12h.01M12 12h.01M19 12h.01")
icons.PATHS.setdefault("grid", "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z")
icons.PATHS.setdefault("rows", "M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01")


def clock(ts: float, seconds: bool = True) -> str:
    return time.strftime("%H:%M:%S" if seconds else "%H:%M", time.localtime(ts))


def day_label(ts: float, now: float | None = None) -> str:
    now = time.time() if now is None else now
    day = time.strftime("%Y-%m-%d", time.localtime(ts))
    if day == time.strftime("%Y-%m-%d", time.localtime(now)):
        return tr("今天")
    if day == time.strftime("%Y-%m-%d", time.localtime(now - 86400)):
        return tr("昨天")
    return day


def auto_title(names: Sequence[str], texts: Sequence[str]) -> str:
    """没手动起名的会话叫什么：认出了有名字的人就写和谁，否则取开头第一句像样的话。"""
    if names:
        return tr("和 {names}", names="、".join(names[:3])) + (" …" if len(names) > 3 else "")
    cleaned = [" ".join(text.split()) for text in texts]
    first = next((t for t in cleaned if len(t) >= 6), next((t for t in cleaned if t), ""))
    return first if len(first) <= 24 else first[:24] + "…"


def session_name(session: dict, names: Sequence[str], texts: Sequence[str]) -> str:
    """自己起的名字，没有就用去过的世界、聊过的人或头一句话。"""
    world = session.get("world")
    if world and int(session.get("worlds") or 0) > 1:
        world = tr("{world} 等 {n} 个世界", world=world, n=session["worlds"])
    return str(session.get("title") or world or auto_title(names, texts) or tr("会话"))


def session_title(session: dict, names: Sequence[str], texts: Sequence[str]) -> str:
    """「#编号 名字」。"""
    return f"#{session['number']}  {session_name(session, names, texts)}"


def segment_label(part: dict) -> str:
    """「世界名 · 21:34–22:10 · 18 句 · 12 人」。"""
    text = (f"{part['world']} · {clock(part['start'], False)}–{clock(part['end'], False)}"
            f" · {tr('{n} 句', n=part['lines'])}")
    if part["people"]:
        text += " · " + tr("{n} 人", n=part["people"])
    return text


def _names(names: list[str]) -> str:
    text = "、".join(names[:4])
    return text if len(names) <= 4 else tr("{names} 等 {n} 人", names=text, n=len(names))


def presence_text(events: list[dict]) -> str:
    """挨在一起的几条进出合成一行。"""
    parts = [clock(events[0]["ts"], False)]
    joined = list(dict.fromkeys(e["name"] for e in events if e["kind"] == "join"))
    left = list(dict.fromkeys(e["name"] for e in events if e["kind"] == "leave"))
    if joined:
        parts.append(tr("{names} 加入了", names=_names(joined)))
    if left:
        parts.append(tr("{names} 离开了", names=_names(left)))
    return " · ".join(parts)


def duration_label(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return tr("不到 1 分钟")
    if minutes < 60:
        return tr("{m} 分钟", m=minutes)
    return tr("{h} 小时 {m} 分", h=minutes // 60, m=minutes % 60)


def size_label(size: float) -> str:
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.2f} GB"
    return f"{size / 1024 ** 2:.1f} MB"


def guess_languages(texts: Sequence[str], limit: int = 3) -> list[str]:
    """按文字种类粗分这场出现过哪些语言（识别结果不带语言标记）。多的在前。"""
    counts: dict[str, int] = {}
    for text in texts:
        code = script_lang(text)
        if code:
            counts[code] = counts.get(code, 0) + 1
    return sorted(counts, key=lambda c: -counts[c])[:limit]


def clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            break
        widget, child = item.widget(), item.layout()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
        elif child is not None:
            clear_layout(child)


def text_label(text: str, role: str = "", parent: QWidget | None = None,
               wrap: bool = False) -> QLabel:
    """显示识别出来的文字：永远按纯文本，别人嘴里的尖括号不能变成富文本。"""
    label = QLabel(parent)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    if role:
        label.setProperty("role", role)
    if wrap:
        label.setWordWrap(True)
        policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)      # 换掉整个策略会丢掉它，滚动区就算不出总高
        label.setSizePolicy(policy)
        label.setMinimumWidth(80)
    return label


def _found(text: str, needle: str) -> list[tuple[int, int]]:
    """`needle` 在文字里的每一处（不分大小写）。"""
    return [m.span() for m in re.finditer(re.escape(needle), text, re.IGNORECASE)] if needle else []


def mark_found(label: QLabel, needle: str) -> None:
    """把搜到的字标上底色。文字先转义，别人嘴里的尖括号还是照原样显示。"""
    text = label.text()
    spots = _found(text, needle)
    if not spots:
        return
    label.setProperty("plain", text)
    out, at = [], 0
    for start, stop in spots:
        out += [escape(text[at:start]), f'<span style="background-color:{current_tokens().warn};'
                f'color:#1b1300">{escape(text[start:stop])}</span>']
        at = stop
    out.append(escape(text[at:]))
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setText("".join(out).replace("\n", "<br>"))


def snippet(texts: Iterable[str], needle: str, before: int = 12, length: int = 60) -> str:
    """搜到的那一处前后各留一点，好放进一行里。"""
    for text in texts:
        line = " ".join(text.split())
        spots = _found(line, needle)
        if spots:
            start = max(0, spots[0][0] - before)
            return ("…" if start else "") + line[start:start + length]
    return ""


def icon_button(name: str, tip: str, parent: QWidget | None = None) -> QToolButton:
    button = QToolButton(parent)
    button.setAutoRaise(True)
    button.setFixedSize(28, 28)
    button.setToolTip(tip)
    button.setAccessibleName(tip)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    tokens = current_tokens()
    # 「···」本身就只有三个小点，用暗色几乎看不见
    button.setIcon(icons.icon(name, tokens.text if name == "more" else tokens.dim, 16,
                              2.8 if name == "more" else 1.8))
    return button


def star_button(on: bool, parent: QWidget | None = None) -> QToolButton:
    """收藏开关：收藏的会话录音不会被自动清理。"""
    tip = tr("取消收藏") if on else tr("收藏（录音不会被自动清理）")
    button = icon_button("star", tip, parent)
    button.setObjectName("Star")
    button.setCheckable(True)
    button.setChecked(on)
    tokens = current_tokens()
    button.setIcon(icons.icon("star_on" if on else "star", tokens.warn if on else tokens.dim, 16))
    return button


def restyle(widget: QWidget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


BUCKETS = 20                     # 一场会话切成几段画热闹程度


def activity(voices: Sequence[tuple[float, Sequence[object]]],
             buckets: int = BUCKETS) -> list[dict[object, float]]:
    """把「每句是谁说的」按时间分段：每段里各人几句（几个人合说的一句平分）。"""
    out: list[dict[object, float]] = [{} for _ in range(buckets)]
    if not voices:
        return out
    first = voices[0][0]
    span = max(voices[-1][0] - first, 1e-6)
    for ts, keys in voices:
        slot = out[min(buckets - 1, int((ts - first) / span * buckets))]
        for key in keys:
            slot[key] = slot.get(key, 0.0) + 1.0 / len(keys)
    return out


class _Segmented(QWidget):
    """分成几段、每段各有说明的图：指着哪段哪段亮，其余压暗。"""

    def __init__(self, tips: Sequence[str], parent: QWidget | None) -> None:
        super().__init__(parent)
        self.tips = list(tips)
        self.hover = -1
        self.setMouseTracking(True)

    def segment_at(self, x: float) -> int:
        raise NotImplementedError

    def segment_rect(self, index: int) -> QRect:
        raise NotImplementedError

    def tip_at(self, pos: QPoint) -> tuple[str, QRect]:
        index = self.segment_at(pos.x())
        if index != self.hover:
            self.hover = index
            self.update()
        if not 0 <= index < len(self.tips):
            return "", QRect()
        return self.tips[index], self.segment_rect(index)

    def tip_left(self) -> None:
        self.hover = -1
        self.update()

    def _fade(self, painter: QPainter, index: int) -> None:
        painter.setOpacity(1.0 if self.hover in (-1, index) else 0.4)


class ActivityBars(_Segmented):
    """一排小柱子：高度是那段时间的句数，柱子里按人分颜色。`columns`：[[(句数, 颜色)]]。"""

    HEIGHT = 30

    def __init__(self, columns: Sequence[Sequence[tuple[float, str]]],
                 parent: QWidget | None = None, tips: Sequence[str] = ()) -> None:
        super().__init__(tips, parent)
        self.columns = [list(c) for c in columns]
        self.setFixedHeight(self.HEIGHT)

    def segment_at(self, x: float) -> int:
        if not self.columns or self.width() <= 0:
            return -1
        return max(0, min(len(self.columns) - 1, int(x * len(self.columns) / self.width())))

    def segment_rect(self, index: int) -> QRect:
        step = self.width() / len(self.columns)
        return QRect(round(index * step), 0, max(1, round(step - 2)), self.height())

    def paintEvent(self, _event) -> None:
        top = max((sum(w for w, _c in c) for c in self.columns), default=0.0)
        if not self.columns:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        step = self.width() / len(self.columns)
        for index, column in enumerate(self.columns):
            total = sum(w for w, _c in column)
            box = QRectF(index * step, 0, max(1.0, step - 2), 2.0)
            if index == self.hover:                 # 指着的那段垫一层强调色
                back = QColor(current_tokens().accent)
                back.setAlphaF(0.25)
                painter.setOpacity(1.0)
                painter.fillRect(QRectF(box.x(), 0, box.width(), self.height()), back)
            self._fade(painter, index)
            if total <= 0:                          # 这段没人说话：留一道浅底
                box.moveBottom(self.height())
                painter.fillRect(box, QColor(current_tokens().border))
                continue
            height = max(3.0, self.height() * total / top)
            box.setHeight(height)
            box.moveBottom(self.height())
            clip = QPainterPath()
            clip.addRoundedRect(box, 1.5, 1.5)
            painter.save()
            painter.setClipPath(clip)
            y = box.bottom()
            for weight, color in column:
                part = height * weight / total
                y -= part
                painter.fillRect(QRectF(box.x(), y, box.width(), part + 0.5), QColor(color))
            painter.restore()
        painter.end()


class ElidedLabel(QLabel):
    """一行放不下就在末尾打省略号；`text()` 还是完整的。"""

    def __init__(self, text: str, role: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty("role", role)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(40)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        area = self.contentsRect()
        shown = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                              area.width())
        painter.drawText(area, self.alignment(), shown)
        painter.end()


class ScrollBody(QWidget):
    """滚动区里装换行文字的容器。

    默认的最小高度是按最窄宽度换行算出来的，滚动区照着撑，底下会多出一大截空白。
    不报最小高度，滚动区就改按实际宽度问 `heightForWidth`。
    """

    def minimumSizeHint(self) -> QSize:
        return QSize(super().minimumSizeHint().width(), 0)


class ClickFrame(QFrame):
    clicked = Signal()

    def __init__(self, role: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", role)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
                event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


def avatar_text(name: str) -> str:
    """头像里的那个字：名字的第一个（Juke → J，阿月 → 阿）。"""
    return name.strip()[:1].upper() or "?"


class Avatar(QWidget):
    #: 只有 `set_clickable` 过的头像会发
    clicked = Signal()
    _clickable = False

    def set_clickable(self, tip: str) -> None:
        self._clickable = True
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if (self._clickable and event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def __init__(self, letter: str, color: str, size: int = 30,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.letter, self.color = letter, color
        self.setFixedSize(size, size)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.color))
        painter.drawEllipse(self.rect())
        font = QFont(self.font())
        font.setPixelSize(max(10, self.height() * 2 // 5))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#071018"))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.letter)
        painter.end()


class AvatarStack(Avatar):
    """几个人混在一句里：头像错开摊成一排，左边的压在右边上面。`faces`：[(字, 颜色)]。"""

    STEP = 0.6                      # 相邻两个错开直径的几成

    def __init__(self, faces: Sequence[tuple[str, str]], size: int = 30,
                 parent: QWidget | None = None, ring: str = "",
                 step: float = STEP, tips: Sequence[str] = ()) -> None:
        super().__init__("", "#000000", size, parent)
        self.step = step
        self.tips = list(tips)                        # 给了就一个头像一条说明
        self.setMouseTracking(True)
        self.faces = list(faces)
        self.ring = ring or current_tokens().bg       # 描边用底下那层的颜色
        self.letter = "".join(letter for letter, _color in self.faces)
        self.setFixedSize(size + int(size * step) * (len(self.faces) - 1), size)

    def tip_at(self, pos: QPoint) -> tuple[str, QRect]:
        if not self.tips:
            return self.toolTip(), self.rect()
        for index, tip in enumerate(self.tips):       # 从左数起第一个盖住这点的就是最上面那张
            left = index * int(self.height() * self.step)
            if left <= pos.x() < left + self.height():
                return tip, QRect(left, 0, self.height(), self.height())
        return "", QRect()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        size = self.height()
        font = QFont(self.font())
        font.setPixelSize(max(10, size * 2 // 5))
        font.setBold(True)
        painter.setFont(font)
        for index in range(len(self.faces) - 1, -1, -1):
            letter, color = self.faces[index]
            circle = QRectF(index * int(size * self.step), 0, size, size).adjusted(1, 1, -1, -1)
            painter.setPen(QPen(QColor(self.ring), 2))                # 描一圈底色分开两张
            painter.setBrush(QColor(color))
            painter.drawEllipse(circle)
            painter.setPen(QColor("#071018"))
            painter.drawText(circle, Qt.AlignmentFlag.AlignCenter, letter)
        painter.end()


def line_people(line: dict, shown: dict[int, dict]) -> list[int | None]:
    """一句里认出来的人（按出现顺序）。切出的段只标了一部分时，末尾补一个 None。"""
    found: list[int | None] = [line["person"]] if line["person"] in shown else []
    voices = [p for p in line["parts"] if p["kind"] == "voice"]
    for part in line["parts"]:
        if part.get("person") in shown and part["person"] not in found:
            found.append(part["person"])
    if found and not line["person"] and any(p.get("person") not in shown for p in voices):
        found.append(None)
    return found


def is_unmarked(line: dict, shown: dict[int, dict]) -> bool:
    """扬声器通道里还没认全的句子：整句没人认领，切出的段也没有全标上。"""
    if line["channel"] != "speaker" or line["person"] in shown:
        return False
    voices = [p for p in line["parts"] if p["kind"] == "voice"]
    return not voices or any(p.get("person") not in shown for p in voices)


class ShareBar(_Segmented):
    """百分百横条：各人说了几句按比例分颜色。`parts`：[(权重, 颜色)]。"""

    def __init__(self, parts: Sequence[tuple[float, str]],
                 parent: QWidget | None = None, tips: Sequence[str] = ()) -> None:
        super().__init__(tips, parent)
        self.parts = [(max(0.0, w), c) for w, c in parts]
        self.setFixedHeight(8)

    def segment_at(self, x: float) -> int:
        total = sum(weight for weight, _color in self.parts)
        if total <= 0:
            return -1
        end = 0.0
        for index, (weight, _color) in enumerate(self.parts):
            end += self.width() * weight / total
            if x < end:
                return index
        return len(self.parts) - 1

    def segment_rect(self, index: int) -> QRect:
        total = sum(weight for weight, _color in self.parts)
        left = self.width() * sum(w for w, _c in self.parts[:index]) / total
        width = self.width() * self.parts[index][0] / total
        return QRect(round(left), 0, max(1, round(width)), self.height())

    def paintEvent(self, _event) -> None:
        total = sum(weight for weight, _color in self.parts)
        if total <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), 4, 4)
        painter.setClipPath(clip)
        x = 0.0
        for index, (weight, color) in enumerate(self.parts):
            width = self.width() * weight / total
            self._fade(painter, index)
            painter.fillRect(QRectF(x, 0, width + 0.5, self.height()), QColor(color))
            x += width
        painter.end()
