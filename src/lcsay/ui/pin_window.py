"""扬声器窗口 / 图像识别结果窗口：可拖动、可缩放、置顶的聊天式字幕窗。

行为：
- 一「条」= 一行原文 +（可选）跟在它下面的那行译文；译文按原句配对挂到自己那一句下面
- 实时字幕先占一行（还在猜时更浅），定稿后变成正式原文，等译文
- 视口贴底时新行进来自动跟随；用户往上翻就停下
- 三个按钮（齿轮 / 复制 / 关闭）只在鼠标进入窗口时出现
- `stateless=True`（图像识别）：没有时间戳、没有历史设置、不落盘样式、按内容自动长高

列表用 QListView + 自绘 delegate：两千条也只画看得见的那几条。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QIcon,
    QPainter,
    QPen,
    QTextCharFormat,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListView,
    QPushButton,
    QSlider,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import fonts
from ..i18n import tr
from ..outputs import set_clipboard
from ..palette import CALLED, blend
from ..pin_model import (
    DEFAULT_LINES,
    DEFAULT_WIDTH,
    GAP,
    GROUP_GAP,
    HARD_HISTORY_CAP,
    HEADER_H,
    MIN_HEIGHT,
    MIN_WIDTH,
    OUTLINE,
    PAD,
    SURFACE,
    PinStyle,
    Row,
    cap_text,
    split_lines,
    stamp,
)
from ..speakers import COLORS
from . import icons
from .screens import ScreenKeeper
from .speaker_names import lang_tag
from .text_units import to_units
from .theme import BOLD, Tokens, tokens_for
from .widgets.controls import SpinBox, ToggleSwitch

log = logging.getLogger("ui.pin")

RADIUS = 12                   # 卡片圆角
EDGE = 6                      # 边框缩放的抓取宽度（px）
BTN = 24                      # 标题栏图标按钮尺寸
TITLE_PX = 16                 # 标题字号（12 pt）
STATUS_PX = 13                # 标题后面那句状态的字号（10 pt）
COMMIT_MS = 250               # 齿轮面板连续改动合并落盘
FIT_SCREEN = 0.6              # 一次性窗口自动长高的上限：屏幕高度的六成
COPIED_MS = 1200              # 复制成功后图标换成对勾停多久
HOVER_MIX, PRESS_MIX = 0.16, 0.28    # 按钮悬浮 / 按下的底色：往文字色里掺多少

GEAR_PATH = ("M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 "
             "2.8l-.1-.1a1.7 1.7 0 0 0-2.9 1.2V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-2.9-1.2l-.1.1a2 "
             "2 0 1 1-2.8-2.8l.1-.1A1.7 1.7 0 0 0 3 14.6H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 "
             "1.2-2.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1A1.7 1.7 0 0 0 9 4.6V3a2 2 0 1 1 4 0v.1a1.7 "
             "1.7 0 0 0 2.9 1.2l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0 1.2 2.9H21a2 2 0 1 1 "
             "0 4h-.1a1.7 1.7 0 0 0-1.5 1z")
icons.PATHS.setdefault("gear", GEAR_PATH)
icons.PATHS.setdefault("save", "M12 4v10M8 10.5l4 4 4-4M5 19h14")
icons.PATHS.setdefault("check", "M5 12.5l4.5 4.5L19 7.5")

_LIVE = ("live", "live-dim")
MINE_COLOR = "#4cc2ff"          # 「我」的名字颜色
NOTE_COLOR = "#8fd3b6"          # 插件提示前面的插件名


# ---------------------------------------------------------------------------
# 数据：一条一项的列表模型
# ---------------------------------------------------------------------------
class PinFeed(QAbstractListModel):
    """窗口里的所有条目。写入方法都在主线程调。"""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.rows: list[Row] = []
        self._next_uid = 0
        self.history_limit = 0                  # 0 = 无限（实际封顶 HARD_HISTORY_CAP）
        #: 还没有实时行时先到的「暂定说话人」：等实时行出现再挂上去（标签、颜色）
        self._provisional: tuple[str, str] | None = None
        self._spatial_pending: tuple[float, str] | None = None
        self._name_pending = ""
        #: 名字 → 颜色。一个名字从第一次出现起就固定一个颜色，不管是声音认出来的还是名牌上看到的
        self._colors: dict[str, str] = {}
        #: VRChat 名字 → 你给这个人起的名字
        self._alias: dict[str, str] = {}

    # ---------- Qt 模型接口 ----------
    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index: QModelIndex | QPersistentModelIndex,
             role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.UserRole:
            return row
        if role == Qt.ItemDataRole.DisplayRole:
            return row.src
        return None

    def _row_index(self, row: Row) -> int:
        for i in range(len(self.rows) - 1, -1, -1):     # 改的多半是最新那几行
            if self.rows[i] is row:
                return i
        return -1

    def _changed(self, row: Row) -> None:
        i = self._row_index(row)
        if i >= 0:
            index = self.index(i, 0)
            self.dataChanged.emit(index, index)

    def by_uid(self, uid: int | None) -> Row | None:
        if uid is None:
            return None
        return next((row for row in self.rows if row.uid == uid), None)

    # ---------- 写入 ----------
    def add_row(self, src: str, dst: str = "", kind: str = "normal", ts: float | None = None,
                pairable: bool = False, key: str | None = None) -> Row:
        self._next_uid += 1
        row = Row(uid=self._next_uid, ts=float(ts) if ts is not None else time.time(),
                  src=src, dst=dst, kind=kind, pairable=pairable,
                  key=(key if key is not None else src).strip())
        position = len(self.rows)
        self.beginInsertRows(QModelIndex(), position, position)
        self.rows.append(row)
        self.endInsertRows()
        self.trim()
        return row

    def cap(self) -> int:
        limit = int(self.history_limit or 0)
        return limit if limit > 0 else HARD_HISTORY_CAP

    def trim(self) -> None:
        """超出上限就丢掉最旧的几条。"""
        drop = len(self.rows) - self.cap()
        if drop <= 0:
            return
        self.beginRemoveRows(QModelIndex(), 0, drop - 1)
        del self.rows[:drop]
        self.endRemoveRows()

    def remove(self, row: Row) -> None:
        i = self._row_index(row)
        if i < 0:
            return
        self.beginRemoveRows(QModelIndex(), i, i)
        del self.rows[i]
        self.endRemoveRows()

    def clear(self) -> None:
        self.beginResetModel()
        self.rows = []
        self._next_uid = 0
        self._colors.clear()
        self._alias.clear()
        self.endResetModel()

    def append(self, text: str, meta: dict | None = None, kind: str = "normal",
               pairable: bool = False) -> None:
        """追加文本；带换行就拆成多条，共用同一个时间戳。"""
        ts = (meta or {}).get("ts")
        for part in split_lines(text):
            item = cap_text(part)
            if item:
                self.add_row(item, kind=kind, ts=ts, pairable=pairable, key=part)

    def set_translation(self, text: str, meta: dict | None = None) -> None:
        """把译文挂到**它自己那一句**原文下面（按原句找，找不到才按先后兜底）。"""
        item = cap_text(" ".join(split_lines(text)))
        if not item:
            return
        meta = meta or {}
        untranslated = bool(meta.get("untranslated"))
        roman = "" if untranslated else str(meta.get("roman") or "")
        target = self.find_pairable(str(meta.get("src") or ""))
        if target is None:
            self.append(item, meta, kind="note" if untranslated else "normal")
            if roman and self.rows:
                self.rows[-1].roman = roman
                self.rows[-1].inline = bool(meta.get("roman_inline"))
                self._changed(self.rows[-1])
            return
        target.pairable = False                 # 这一句的配对机会用掉了
        target.line = int(meta.get("line") or target.line)
        target.src_roman = str(meta.get("src_roman") or "")
        target.inline = bool(meta.get("roman_inline"))
        if untranslated:
            if target.draft:                    # 半句译文不能冒充整句的
                target.dst, target.draft = "", False
                self._changed(target)
            elif target.src_roman:
                self._changed(target)
            return                              # 翻译没出来：只留上面那行原文
        target.draft = False
        target.dst, target.roman = item, roman
        self._changed(target)

    def find_pairable(self, src: str) -> Row | None:
        key = (src or "").strip()
        waiting = [row for row in self.rows
                   if row.pairable and (not row.dst or row.draft) and row.src]
        if key:
            for row in waiting:
                if row.key == key:
                    return row
            squashed = "".join(key.split())
            for row in waiting:
                if "".join(row.key.split()) == squashed:
                    return row
        return waiting[0] if waiting else None

    def add_source(self, text: str, line: int = 0) -> None:
        """没开实时字幕时的原文行：先占一行，译文回来挂到它下面。"""
        key = (text or "").strip()
        if key:
            self.add_row(cap_text(key), pairable=True, key=key).line = line

    def know_person(self, label: str, vrc: str, color: str) -> None:
        """声音认出了一个有名字的人：之后名牌上再看到 TA，直接用同样的称呼和颜色。"""
        shade = self._color_for(label, color)
        if vrc and vrc != label:
            self._alias[vrc], self._colors[vrc] = label, shade

    def _color_for(self, label: str, offered: str = "") -> str:
        """这个名字用什么颜色；第一次见到就定下来（没给颜色的挑一个还没人用的）。"""
        name = label.removesuffix("?")
        if not name:
            return offered
        if name not in self._colors:
            used = set(self._colors.values())
            self._colors[name] = offered or next(
                (c for c in COLORS if c not in used), COLORS[len(self._colors) % len(COLORS)])
        return self._colors[name]

    def set_speaker(self, src: str, label: str, color: str, line: int = 0,
                    named: bool = False) -> bool:
        """给那一句挂上说话人。有句号按句号找；没有就按原文从新到旧找没标过的行。"""
        mine = [row for row in self.rows if line and row.line == line]
        for row in mine:
            self._label(row, label, color, named)
        if mine:
            return True
        key = (src or "").strip()
        same = [row for row in reversed(self.rows) if row.key == key and row.kind not in _LIVE]
        if not key or not same:
            return False
        row = next((item for item in same if not item.speaker or item.tagged), same[0])
        self._label(row, label, color, named)
        return True

    def _label(self, row: Row, label: str, color: str, named: bool) -> None:
        if row.tagged and not named and not row.speaker.endswith("?"):
            return                              # 名牌已经认出名字了，不换回编号
        if named:
            color = self._color_for(label, color)
        row.speaker, row.speaker_color, row.named, row.tagged = label, color, named, False
        self._changed(row)

    def set_crowd(self, src: str, line: int = 0) -> None:
        """那一句里混了几个人的声音。找行的办法同 `set_speaker`。"""
        rows = [row for row in self.rows if line and row.line == line]
        if not rows:
            key = (src or "").strip()
            rows = [row for row in reversed(self.rows)
                    if key and row.key == key and row.kind not in _LIVE and not row.crowd][:1]
        for row in rows:
            row.crowd = True
            self._changed(row)

    def set_called(self, src: str, line: int = 0, final: bool = False) -> None:
        """叫到我的那一句：说到一半就标在正在说的那行，说完才听出来的按句号或原文找。"""
        live = None if final else self.by_uid(self.live_uid)
        for row in self._spoken(line, src) if final else [live] if live is not None else []:
            if not row.called:
                row.called = True
                self._changed(row)

    def add_mine(self, src: str, dst: str = "", roman: str = "", ts: float | None = None,
                 src_roman: str = "", inline: bool = False) -> None:
        """我自己说的一句：整句连译文一起进来，不参与配对（免得抢了对方那行的译文）。"""
        src, dst = (cap_text(" ".join(split_lines(x))) for x in (src, dst))
        if not (src or dst):
            return
        if not src or src == dst:
            src, dst = src or dst, ""
        row = self.add_row(src, dst, ts=ts)
        row.mine, row.speaker, row.speaker_color = True, tr("我"), MINE_COLOR
        row.roman = roman if dst else ""
        row.src_roman, row.inline = src_roman, inline
        self._changed(row)

    def add_note(self, who: str, text: str) -> None:
        """插件给我看的一行：和「我」的行一样不参与配对。"""
        text = cap_text(" ".join(split_lines(text)))
        if text:
            row = self.add_row(text)
            row.mine = row.note = True
            row.speaker, row.speaker_color = who, NOTE_COLOR
            self._changed(row)

    # ---------- 实时字幕 ----------
    @property
    def live_uid(self) -> int | None:
        for row in reversed(self.rows):
            if row.kind in _LIVE:
                return row.uid
        return None

    def _start_live(self) -> Row:
        """新开一行「正在说」，先到的说话人、方位、名牌都归它。"""
        row = self.add_row("", kind="live-dim", pairable=True)
        if self._provisional is not None:
            row.speaker, row.speaker_color = self._provisional
            self._provisional = None
        if self._spatial_pending is not None:
            row.pan, row.dist = self._spatial_pending
            self._spatial_pending = None
        if self._name_pending:
            self._tag(row, f"{self._name_pending}?")
            self._name_pending = ""
        return row

    def update_caption(self, stable: str, tentative: str = "") -> None:
        row = self.by_uid(self.live_uid)
        if row is None:
            if not (stable or tentative):
                return
            row = self._start_live()
        stable = (stable or "").strip()
        tentative = (tentative or "").strip()
        src = cap_text(stable or tentative)
        # 有确定的部分：确定的画正常色，后面还在猜的接着画淡色（和悬浮栏一样）；
        # 一个字都还没确定时整行都是猜的，保持原来的淡色整行
        guess = tentative if stable else ""
        if len(src) + len(guess) > 220:
            guess = guess[:max(0, 220 - len(src))]
        kind = "live" if stable else "live-dim"
        if src == row.src and kind == row.kind and guess == row.guess:
            return                              # 没变化就不重画
        row.src, row.key, row.kind, row.guess = src, src, kind, guess
        self._changed(row)

    def _spoken(self, line: int, src: str) -> list[Row]:
        """说完的那一句：有句号按句号找（可能拆成几行），没有就找最近的、原文一样的那行。"""
        done = [row for row in self.rows if row.kind not in _LIVE and not row.mine]
        if line:
            return [row for row in done if row.line == line]
        key = (src or "").strip()
        return [row for row in reversed(done) if key and row.key == key][:1]

    def set_spatial(self, pan: float, dist: str, line: int = 0, src: str = "",
                    final: bool = False) -> None:
        """空间音频：给这一句标上声音的方位。说话中途挂在正在说的那行，那行还没出来先记着；
        说完的按句号或原文找，找不到就算了，不能留给下一句。"""
        if final:
            rows = self._spoken(line, src)
        else:
            live = self.by_uid(self.live_uid)
            if live is None:
                self._spatial_pending = (pan, dist)
            rows = [live] if live is not None else []
        for row in rows:
            if (row.pan, row.dist) != (pan, dist):
                row.pan, row.dist = pan, dist
                self._changed(row)

    def set_name_guess(self, name: str, line: int = 0, src: str = "",
                       final: bool = False) -> None:
        """看名牌认出的说话人。说话中途是猜测（带问号，空名字 = 撤回），说完给最终结果，
        空名字 = 拿不准。

        声纹认出了有名字的人时听声纹的；声纹只给得出「声音 1」这种编号时，换成名牌上的名字。
        """
        if not final:
            row = self.by_uid(self.live_uid)
            if row is None:
                self._name_pending = name       # 那行字还没出来：先记着
            elif not row.named and (name or row.tagged):
                self._tag(row, f"{name}?" if name else "")
            return
        self._name_pending = ""
        for row in self._spoken(line, src):
            if not row.named and (name or row.tagged):
                self._tag(row, name)

    def _tag(self, row: Row, label: str) -> None:
        name = label.removesuffix("?")
        label = self._alias.get(name, name) + label[len(name):]
        if row.speaker != label:
            # 颜色跟着名字走：清掉再等声音认出来的话，每说完一句字就白一下再变回来
            row.speaker, row.speaker_color, row.tagged = label, self._color_for(label), bool(label)
            self._changed(row)

    def set_provisional(self, label: str, color: str = "", named: bool = False) -> None:
        """句子还没说完时先猜是谁（只在已编号的人里找）。空标签 = 不确定，撤掉猜测。
        定稿后的正式结果（`set_speaker`）会直接盖掉它。"""
        text = f"{label}?" if label else ""
        if label and named:
            color = self._color_for(label, color)
        row = self.by_uid(self.live_uid)
        if row is None:
            self._provisional = (text, color) if text else None
            return
        if row.speaker and not row.speaker.endswith("?"):
            return                              # 已经有正式的了
        if row.tagged and not named:
            return                              # 名牌猜到了名字，不换回编号
        row.tagged = False
        if (row.speaker, row.speaker_color) == (text, color):
            return
        row.speaker, row.speaker_color = text, color
        self._changed(row)

    def draft_translation(self, text: str) -> None:
        """正在说的那一行下面先挂半句译文。"""
        row = self.by_uid(self.live_uid)
        item = cap_text(" ".join(split_lines(text)))
        if row is None or not item or item == row.dst:
            return
        row.dst, row.draft = item, True
        self._changed(row)

    def finish_caption(self, text: str | None = None, line: int = 0) -> int | None:
        row = self.by_uid(self.live_uid)
        final = (text or "").strip()
        if row is None:
            if not final:
                return None
            row = self._start_live()            # 话很短，没来得及预览就说完了：原文当场放上去
        row.line = line
        self._provisional = None
        self._name_pending = ""
        if final:
            row.src = cap_text(final)
            row.key = final
        row.kind, row.guess = "normal", ""
        if not row.src:
            self.remove(row)
            return None
        self._changed(row)
        return row.uid

    def drop_caption(self, uid: int | None = None) -> None:
        row = self.by_uid(uid if uid is not None else self.live_uid)
        if row is not None:
            self.remove(row)

    # ---------- 复制 ----------
    def copy_text(self, with_time: bool, stateless: bool, with_speaker: bool = True) -> str:
        """窗口内容的纯文本（顺序与显示一致）。"""
        out: list[str] = []
        for row in self.rows:
            if row.kind in _LIVE and not row.src:
                continue
            src, src_roman, dst, roman = row.shown()
            if src:
                prefix = stamp(row.ts) if with_time else ""
                who = tr("多人") if row.crowd else row.speaker
                body = f"{who}: {src}" if who and with_speaker else src
                out.append(f"{prefix}  {body}" if prefix else body)
            if src_roman:
                out.append((" " * 10 if with_time else "") + src_roman)
            if dst:
                if with_time:
                    out.append(" " * 10 + dst)
                elif stateless:
                    out.append(dst)
                else:
                    out.append("  " + dst)
            if roman:
                pad = " " * 10 if with_time else ("" if stateless or not dst else "  ")
                out.append(pad + roman)
        return "\n".join(out)


# ---------------------------------------------------------------------------
# 绘制：一条 = 时间戳列 + 原文（换行对齐到时间戳后面）+ 缩进的译文
# ---------------------------------------------------------------------------
class PinView:
    """当前样式下画字要用的东西（字体、颜色、缩进）。窗口换样式时整体换掉。"""

    def __init__(self, style: PinStyle, tokens: Tokens) -> None:
        self.pin_style = style
        view = tokens_for(style.theme) if style.theme in ("dark", "light") else tokens
        self.tokens = view
        self.bg = SURFACE.get(view.name, view.surface)
        self.outline = OUTLINE.get(view.name, view.border)
        self.faint = blend(view.dim, self.bg, 0.35)
        self.font = self._font(style.font_size)
        self.small = self._font(style.font_size - 1)
        self.time_font = self._font(style.font_size - 2)
        self.line_h = float(style.line_height)
        indent = 0.0
        if style.show_time:
            indent = QFontMetricsF(self.time_font).horizontalAdvance("00:00:00") + 10
        self.indent = indent
        self.dst_indent = indent if indent else 14.0

    def _font(self, pt: int) -> QFont:
        font = _pin_font(self.pin_style.font_family)
        font.setPixelSize(max(9, round(max(7, pt) * 4 / 3)))
        return font

    def colors(self, kind: str) -> tuple[QFont, str]:
        t = self.tokens
        return {
            "error": (self.small, t.danger),
            "note": (self.small, t.dim),
            "live": (self.font, t.dim),
            "live-dim": (self.font, self.faint),
        }.get(kind, (self.font, t.text))


def _pin_font(family: str) -> QFont:
    """用户选的字体打头，后面接界面字体链补缺字。"""
    font = QFont()
    font.setFamilies([family, *fonts.families()])
    return font


def _layout(text: str, font: QFont, width: float, line_h: float,
            *marks: tuple[int, int, str] | None) -> tuple[QTextLayout, float]:
    """按固定行高排版：中文没有空格，所以词边界和任意位置都允许断行。"""
    layout = QTextLayout(text, font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    spans = []
    for mark in marks:                          # (起点, 长度, 颜色)：光标、说话人名
        if mark is None:
            continue
        start, length, color = mark
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color))
        span = QTextLayout.FormatRange()
        span.start = to_units(text, start)
        span.length = to_units(text, start + length) - span.start
        span.format = fmt
        spans.append(span)
    if spans:
        layout.setFormats(spans)
    metrics = QFontMetricsF(font)
    pad = max(0.0, (line_h - metrics.height()) / 2)
    y = 0.0
    layout.beginLayout()
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(max(10.0, width))
        line.setPosition(QPointF(0, y + pad))
        y += max(line_h, metrics.height())
    layout.endLayout()
    return layout, y


class PinDelegate(QStyledItemDelegate):
    def __init__(self, window: PinWindow) -> None:
        super().__init__(window)
        self.window = window

    def _parts(self, row: Row, width: float, first: bool):
        view = self.window.view
        top = 0.0 if first else GROUP_GAP
        font, color = view.colors(row.kind)
        parts = []
        if row.kind in _LIVE and not row.src:
            layout, h = _layout("▍", view.font, width, view.line_h,
                                (0, 1, view.tokens.accent))
            parts.append((layout, QPointF(0, top), view.tokens.accent))
            return parts, top + h
        src, src_roman, dst, roman = row.shown()
        who = row.speaker if row.speaker and (row.mine or view.pin_style.show_speaker) else ""
        tag = lang_tag(row.src) if view.pin_style.show_lang and not row.note else ""
        tint = row.speaker_color
        if row.crowd:                           # 不止一个人：只说「多人」，不挂某一个人的名字和颜色
            who, tint = tr("多人"), ""
        marks = [x for x in (tag, who) if x]
        head = f"{' '.join(marks)}  " if marks else ""
        if view.pin_style.color_text and tint:
            color = tint
        guess = row.guess if row.kind in _LIVE else ""
        text = head + src + guess + (" ▍" if row.kind in _LIVE else "")
        caret = (len(head + src + guess) + 1, 1, view.tokens.accent) if row.kind in _LIVE else None
        name = (0, len(head), tint or view.tokens.dim) if head else None
        dim = (len(head + src), len(guess), view.faint) if guess else None
        left = view.indent
        layout, h = _layout(text, font, width - left, view.line_h, caret, name, dim)
        parts.append((layout, QPointF(left, top), color))
        y = top + h
        if src_roman:
            layout, h = _layout(src_roman, view.small, width - left, view.line_h)
            parts.append((layout, QPointF(left, y), view.tokens.dim))
            y += h
        if dst:
            layout, h = _layout(dst, view.font, width - view.dst_indent, view.line_h)
            parts.append((layout, QPointF(view.dst_indent, y + 2),
                          tint if view.pin_style.color_text and tint else view.tokens.accent))
            y += h + 2
        if roman:
            # 没配到原句时译文就在原文位置上，拼音跟它对齐
            offset = view.dst_indent if dst else left
            layout, h = _layout(roman, view.small, width - offset, view.line_h)
            parts.append((layout, QPointF(offset, y), view.tokens.dim))
            y += h
        return parts, y

    def tall(self, row: Row, width: float, first: bool) -> int:
        """这一行多高。每次排版都会把所有行问一遍，四百行全重新折行一次要二十多毫秒，说一句话要排好几次：
        决定高度的东西一样没变，就用上次量的。"""
        now = (width, first, self.window.view, row.kind, row.src, row.guess, row.dst, row.roman,
               row.src_roman, row.inline, row.speaker, row.mine, row.crowd, row.note)
        if not row.measured or row.measured[0] != now:
            row.measured = (now, int(self._parts(row, width, first)[1] + 0.999))
        return row.measured[1]

    def sizeHint(self, option: QStyleOptionViewItem,
                 index: QModelIndex | QPersistentModelIndex) -> QSize:
        rows, at = self.window.feed.rows, index.row()
        if not 0 <= at < len(rows):
            return QSize(0, 0)
        width = self.window.row_width()
        return QSize(int(width), self.tall(rows[at], width, at == 0))

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex | QPersistentModelIndex) -> None:
        row = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(row, Row):
            return
        view = self.window.view
        rect = QRectF(option.rect)
        first = index.row() == 0
        parts, _h = self._parts(row, rect.width() - 4, first)
        painter.save()
        if row.called:                          # 叫到我的那句：铺一层淡金色，左边一条金线
            box = rect.adjusted(0, 0 if first else GROUP_GAP, 0, 0)
            tint = QColor(CALLED)
            tint.setAlphaF(0.16)
            painter.fillRect(box, tint)
            painter.fillRect(QRectF(box.left(), box.top(), 3, box.height()), QColor(CALLED))
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        if view.pin_style.show_time and row.src and not (row.kind in _LIVE and not row.src):
            painter.setFont(view.time_font)
            painter.setPen(QColor(view.faint))
            top = rect.top() + (0 if first else GROUP_GAP)
            painter.drawText(QRectF(rect.left(), top, view.indent, view.line_h),
                             int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                             stamp(row.ts))
        for layout, offset, color in parts:
            painter.setPen(QColor(color))
            layout.draw(painter, rect.topLeft() + offset)
        painter.restore()


# ---------------------------------------------------------------------------
# 窗口
# ---------------------------------------------------------------------------
_FLAGS = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
          | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.NoDropShadowWindowHint)


class PinList(QListView):
    """有一行变了，QListView 就把所有行重排一遍。边说边出字时一秒好几次，
    多数时候行高没变，只重画那一行就够。"""

    def __init__(self, window: PinWindow) -> None:
        super().__init__(window)
        self._window = window

    def dataChanged(self, top: QModelIndex | QPersistentModelIndex,
                    bottom: QModelIndex | QPersistentModelIndex, roles=()) -> None:
        window = self._window
        for at in range(top.row(), bottom.row() + 1):
            row = window.feed.rows[at]
            before = row.measured[1] if row.measured else None
            if window._delegate().tall(row, window.row_width(), at == 0) != before:
                super().dataChanged(top, bottom, roles)
                return
            self.update(self.model().index(at, 0))


class PinWindow(QWidget):
    """聊天式字幕窗。`on_close` 在点 × 之后调；`on_style_change` 在样式/尺寸改了之后调。"""

    def __init__(self, tokens: Tokens, title: str = "扬声器通道", x: int = 16, y: int = 16,
                 lines: int = DEFAULT_LINES, width: int = DEFAULT_WIDTH,
                 style: PinStyle | None = None, stateless: bool = False,
                 placeholder: str | None = None,
                 on_move: Callable[[int, int], None] | None = None,
                 on_close: Callable[[], None] | None = None,
                 on_style_change: Callable[[PinStyle], None] | None = None,
                 on_mine: Callable[[bool], None] | None = None,
                 on_save: Callable[[], None] | None = None) -> None:
        super().__init__(None, _FLAGS)
        #: 给了才有「把我说的话也显示进来」那颗按钮（只有扬声器窗口给）
        self.on_mine = on_mine
        self.show_mine = False
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        # 这个窗口多数时间不是活动窗口，不开这项按钮提示就弹不出来
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        self.setMouseTracking(True)
        self.setWindowTitle(title)
        self.tokens = tokens
        self.title = title
        self.stateless = bool(stateless)
        self.on_move = on_move
        self.on_close = on_close
        self.on_style_change = on_style_change
        self.placeholder = placeholder if placeholder is not None else tr("等待声音…")
        self._status = ""
        self._tone = ""
        self._closed = False
        self._follow = True
        #: 正在拖：(按下时指针位置, 窗口当时的位置大小, 拖的哪几条边；0 = 整个挪)
        self._drag: tuple[QPoint, QRect, Qt.Edge] | None = None
        self._autofit = self.stateless         # 用户拖过边框就不再自作主张
        self._panel: StylePanel | None = None

        base = style.normalized() if style is not None else PinStyle(
            width=max(MIN_WIDTH, int(width))).normalized()
        if self.stateless:
            base.show_time = False
            base.history_limit = 0
        self.pin_style = base
        self.view = PinView(self.pin_style, tokens)
        if self.pin_style.height <= 0:
            # 高度按实测行高算：字号、DPI、字体回退都会改变一行有多高
            self.pin_style.height = self.height_for_lines(lines)

        self.feed = PinFeed(self)
        self.feed.history_limit = self.pin_style.history_limit
        self.list = PinList(self)
        self.list.setModel(self.feed)
        self.list.setItemDelegate(PinDelegate(self))
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setResizeMode(QListView.ResizeMode.Adjust)
        self.list.setUniformItemSizes(False)
        self.list.verticalScrollBar().setSingleStep(12)
        self.list.viewport().installEventFilter(self)
        self.list.viewport().setMouseTracking(True)
        self.list.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self.feed.rowsInserted.connect(self._after_change)
        self.feed.dataChanged.connect(self._after_change)
        self.feed.rowsRemoved.connect(self._after_change)
        self.feed.modelReset.connect(self._after_change)

        self.empty = QLabel(self.placeholder, self)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self.buttons: dict[str, QToolButton] = {}
        for name, tip, slot in (("gear", "窗口显示设置", self.open_style_menu),
                                ("copy", "复制窗口内容", self.copy_all),
                                ("close", "关闭", self.close_window)):
            button = QToolButton(self)
            button.setToolTip(tr(tip))
            button.setFixedSize(BTN, BTN)
            button.setAutoRaise(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(slot)
            button.hide()
            self.buttons[name] = button
        if on_mine is not None:
            button = QToolButton(self)
            button.setToolTip(tr("把我说的话也显示进来"))
            button.setAccessibleName(tr("把我说的话也显示进来"))
            button.setFixedSize(BTN, BTN)
            button.setAutoRaise(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _c=False: self._toggle_mine())
            button.hide()
            self.buttons["mic"] = button
        if on_save is not None:             # 图像识别窗口：把框选的那块图存下来
            button = QToolButton(self)
            button.setToolTip(tr("保存框选的图片"))
            button.setAccessibleName(tr("保存框选的图片"))
            button.setFixedSize(BTN, BTN)
            button.setAutoRaise(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _c=False: on_save())
            button.hide()
            self.buttons["save"] = button

        self._hover_timer = QTimer(self)
        self._hover_timer.setInterval(350)
        self._hover_timer.timeout.connect(self._hover_check)
        self._report_timer = QTimer(self)
        self._report_timer.setSingleShot(True)
        self._report_timer.setInterval(COMMIT_MS)
        self._report_timer.timeout.connect(self._report_style)
        self._move_timer = QTimer(self)
        self._move_timer.setSingleShot(True)
        self._move_timer.setInterval(COMMIT_MS)
        self._move_timer.timeout.connect(self._report_move)
        self._copied_timer = QTimer(self)
        self._copied_timer.setSingleShot(True)
        self._copied_timer.setInterval(COPIED_MS)
        self._copied_timer.timeout.connect(self._style_buttons)

        self.setMinimumSize(MIN_WIDTH, MIN_HEIGHT)
        self.resize(self.pin_style.width, self.pin_style.height)
        self.move(int(x), int(y))
        ScreenKeeper(self)
        self._apply_view()

    # ---------- 尺寸 ----------
    def height_for_lines(self, lines: int) -> int:
        return HEADER_H + GAP + max(1, int(lines)) * int(self.view.line_h) + PAD

    def default_geometry(self) -> tuple[int, int]:
        return DEFAULT_WIDTH, self.height_for_lines(DEFAULT_LINES)

    # ---------- 样式 ----------
    def _apply_view(self) -> None:
        self.view = PinView(self.pin_style, self.tokens)
        t = self.view.tokens
        thumb = blend(self.view.bg, t.text, 0.28)
        hot = blend(self.view.bg, t.text, 0.50)
        bar = "8px" if self.pin_style.show_scrollbar else "0px"
        self.list.setStyleSheet(
            f"QListView {{ background: transparent; border: 0; }}"
            f"QScrollBar:vertical {{ background: transparent; width: {bar}; margin: 0; }}"
            f"QScrollBar::handle:vertical {{ background: {thumb}; border-radius: 3px;"
            f" min-height: 24px; margin: 0 1px; }}"
            f"QScrollBar::handle:vertical:hover {{ background: {hot}; }}"
            f"QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}"
            f"QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}")
        self.empty.setStyleSheet(f"color: {self.view.faint}; background: transparent;")
        self.empty.setFont(self.view.small)
        self._style_buttons()
        self.feed.history_limit = self.pin_style.history_limit
        self.feed.trim()
        self.list.doItemsLayout()
        self._layout()
        self.update()

    def _style_buttons(self) -> None:
        """标题栏按钮：悬浮时底色和图标一起提亮，按下更深，× 悬浮变红。"""
        t = self.view.tokens
        hover = blend(self.view.bg, t.text, HOVER_MIX)
        press = blend(self.view.bg, t.text, PRESS_MIX)
        for name, button in self.buttons.items():
            close = name == "close"
            lit = name == "mic" and self.show_mine
            if name == "mic":
                button.setProperty("open", "true" if lit else "false")
            icon = icons.icon(name, t.accent if lit else t.dim, 16)
            # autoRaise 的按钮悬浮时用 Active 那张图
            icon.addPixmap(icons.pixmap(name, "#ffffff" if close else t.text, 16),
                           QIcon.Mode.Active)
            button.setIcon(icon)
            button.setStyleSheet(
                "QToolButton { border: 0; border-radius: 6px; background: transparent; }"
                f"QToolButton:hover {{ background: {t.danger if close else hover}; }}"
                f"QToolButton:pressed {{ background:"
                f" {blend(t.danger, '#000000', 0.22) if close else press}; }}"
                f'QToolButton[open="true"] {{ background: {press}; }}')

    def set_show_mine(self, on: bool) -> None:
        if bool(on) != self.show_mine:
            self.show_mine = bool(on)
            self._style_buttons()

    def _toggle_mine(self) -> None:
        self.set_show_mine(not self.show_mine)
        if self.on_mine is not None:
            self.on_mine(self.show_mine)

    def add_mine(self, src: str, dst: str = "", roman: str = "", ts: float | None = None,
                 src_roman: str = "", inline: bool = False) -> None:
        self.feed.add_mine(src, dst, roman, ts, src_roman, inline)

    def add_note(self, who: str, text: str) -> None:
        self.feed.add_note(who, text)

    def configure_style(self, tokens: Tokens | None = None) -> None:
        """换主界面主题：只在配色是「自动」时跟着变。"""
        if tokens is not None:
            self.tokens = tokens
        self._apply_view()

    def apply_style(self, style: PinStyle) -> None:
        """把（新的）显示配置整体应用一遍；尺寸也按它来。"""
        fresh = style.normalized()
        if fresh.height <= 0:
            fresh.height = self.height()
        if self.stateless:
            fresh.show_time = False
            fresh.history_limit = 0
        self.pin_style = fresh
        if (fresh.width, fresh.height) != (self.width(), self.height()):
            self.resize(fresh.width, fresh.height)
        self._apply_view()

    def _report_style(self) -> None:
        if self.on_style_change is not None and not self.stateless and not self._closed:
            try:
                self.on_style_change(self.pin_style)
            except Exception as exc:            # noqa: BLE001
                log.info("保存窗口样式失败：%s", exc)

    def _report_move(self) -> None:
        if self.on_move is not None and not self._closed:
            self.on_move(self.x(), self.y())

    # ---------- 布局与绘制 ----------
    def _layout(self) -> None:
        w, h = self.width(), self.height()
        top = HEADER_H + GAP
        bottom = max(top + 16, h - PAD + 4)
        self.list.setGeometry(PAD, top, max(40, w - 2 * PAD + 8), bottom - top)
        self.empty.setGeometry(PAD, top, max(40, w - 2 * PAD), bottom - top)
        self.empty.setVisible(not self.feed.rows)
        by = (HEADER_H - BTN) // 2 + 1
        self.buttons["close"].move(w - PAD - BTN + 4, by)
        self.buttons["copy"].move(w - PAD - 2 * BTN, by)
        self.buttons["gear"].move(w - PAD - 3 * BTN - 4, by)
        slot = 4
        if "save" in self.buttons:
            self.buttons["save"].move(w - PAD - slot * BTN - 4, by)
            slot += 1
        if "mic" in self.buttons:
            self.buttons["mic"].move(w - PAD - slot * BTN - 4, by)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout()
        self.list.doItemsLayout()
        self._keep_bottom()
        if (self.width(), self.height()) != (self.pin_style.width, self.pin_style.height):
            self.pin_style.width, self.pin_style.height = self.width(), self.height()
            self._report_style_soon()
        self._place_panel()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._move_timer.start()
        self._place_panel()

    def _report_style_soon(self) -> None:
        if not self.stateless:
            self._report_timer.start()

    def _faded(self, color: str) -> QColor:
        """透明度只作用在背景上，字和图标不跟着变淡。
        至少留 1/255：整块全透明的话鼠标会穿过去，窗口就拖不动了。"""
        out = QColor(color)
        out.setAlpha(max(1, round(self.pin_style.opacity * 255)))
        return out

    def paintEvent(self, _event) -> None:
        view = self.view
        t = view.tokens
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(self._faded(view.outline), 1))
        painter.setBrush(self._faded(view.bg))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5),
                                RADIUS, RADIUS)
        x = float(PAD)
        cy = HEADER_H / 2 + 1
        if self._tone:
            color = {"ok": t.ok, "error": t.danger, "busy": t.accent}.get(self._tone, t.dim)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            painter.drawEllipse(QRectF(x, cy - 5, 10, 10))
            x += 18
        title_font = _pin_font(self.pin_style.font_family)
        title_font.setPixelSize(TITLE_PX)
        title_font.setWeight(QFont.Weight.Medium)
        painter.setFont(title_font)
        painter.setPen(QColor(t.text))
        flags = int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        painter.drawText(QRectF(x, 0, self.width(), HEADER_H + 2), flags, self.title)
        if self._status:
            x += QFontMetricsF(title_font).horizontalAdvance(self.title) + 8
            status_font = _pin_font(self.pin_style.font_family)
            status_font.setPixelSize(STATUS_PX)
            painter.setFont(status_font)
            painter.setPen(QColor(t.dim))
            painter.drawText(QRectF(x, 0, self.width(), HEADER_H + 2), flags, self._status)
        painter.setPen(QPen(self._faded(blend(view.bg, view.outline, 0.7)), 1))
        painter.drawLine(QPointF(PAD, HEADER_H + 0.5), QPointF(self.width() - PAD, HEADER_H + 0.5))
        painter.end()

    def set_status(self, text: str, tone: str | None = None) -> None:
        """标题后面的小字 + 状态圆点：识别中 → 绿，已暂停 → 灰，其余 → 蓝。"""
        if tone is None:
            if text in (tr("识别中"), "识别中"):
                tone = "ok"
            elif text in (tr("已暂停"), "已暂停"):
                tone = "idle"
            else:
                tone = "busy"
        self._status, self._tone = text, tone
        self.update()

    # ---------- 内容变化 ----------
    def _after_change(self, *_args) -> None:
        self.empty.setVisible(not self.feed.rows)
        self._keep_bottom()
        self._fit_content()

    def _delegate(self) -> PinDelegate:
        delegate = self.list.itemDelegate()
        assert isinstance(delegate, PinDelegate)
        return delegate

    def row_width(self) -> float:
        return float(self.list.viewport().width() - 4)

    def _on_scroll(self, _value: int) -> None:
        bar = self.list.verticalScrollBar()
        self._follow = bar.value() >= bar.maximum() - 2

    def _keep_bottom(self) -> None:
        if self._follow:
            QTimer.singleShot(0, self.list.scrollToBottom)

    def _fit_content(self) -> None:
        """一次性窗口：内容多几行就往下拉长（只长不缩），最多到屏幕高度的六成。"""
        if not self._autofit or self._closed:
            return
        delegate, width = self._delegate(), self.row_width()
        pixels = sum(delegate.tall(row, width, i == 0) for i, row in enumerate(self.feed.rows))
        screen = QGuiApplication.primaryScreen()
        screen_h = screen.availableGeometry().height() if screen is not None else 1080
        need = int(HEADER_H + GAP + pixels + PAD + 4)
        target = max(self.height(), min(max(MIN_HEIGHT, int(screen_h * FIT_SCREEN)), need))
        if target != self.height():
            self.resize(self.width(), target)

    # ---------- 写入（转给 feed） ----------
    def append(self, text: str, meta: dict | None = None, kind: str = "normal",
               pairable: bool = False) -> None:
        self.feed.append(text, meta, kind=kind, pairable=pairable)

    def append_error(self, text: str) -> None:
        self.feed.append(text, kind="error")

    def append_note(self, text: str) -> None:
        self.feed.append(text, kind="note")

    def set_translation(self, text: str, meta: dict | None = None) -> None:
        self.feed.set_translation(text, meta)

    def update_caption(self, stable: str, tentative: str = "") -> None:
        self.feed.update_caption(stable, tentative)

    def draft_translation(self, text: str) -> None:
        self.feed.draft_translation(text)

    def finish_caption(self, text: str | None = None, line: int = 0) -> int | None:
        return self.feed.finish_caption(text, line)

    def add_source(self, text: str, line: int = 0) -> None:
        self.feed.add_source(text, line)

    def set_speaker(self, src: str, label: str, color: str, line: int = 0,
                    named: bool = False) -> bool:
        return self.feed.set_speaker(src, label, color, line, named)

    def set_crowd(self, src: str, line: int = 0) -> None:
        self.feed.set_crowd(src, line)

    def set_provisional(self, label: str, color: str = "", named: bool = False) -> None:
        self.feed.set_provisional(label, color, named)

    def know_person(self, label: str, vrc: str, color: str) -> None:
        self.feed.know_person(label, vrc, color)

    def set_called(self, src: str, line: int = 0, final: bool = False) -> None:
        self.feed.set_called(src, line, final)

    def set_spatial(self, pan: float, dist: str, line: int = 0, src: str = "",
                    final: bool = False) -> None:
        self.feed.set_spatial(pan, dist, line, src, final)

    def set_name_guess(self, name: str, line: int = 0, src: str = "",
                       final: bool = False) -> None:
        self.feed.set_name_guess(name, line, src, final)

    def drop_caption(self, uid: int | None = None) -> None:
        self.feed.drop_caption(uid)

    def clear(self) -> None:
        self.feed.clear()

    @property
    def rows(self) -> list[Row]:
        return list(self.feed.rows)

    @property
    def lines(self) -> list[str]:
        return [row.src for row in self.feed.rows if row.src]

    def copy_text(self) -> str:
        return self.feed.copy_text(self.pin_style.show_time and not self.stateless, self.stateless,
                                   self.pin_style.show_speaker)

    def copy_all(self) -> bool:
        text = self.copy_text()
        if not text.strip() or not set_clipboard(text):
            return False
        done = icons.icon("check", self.view.tokens.ok, 16)
        done.addPixmap(icons.pixmap("check", self.view.tokens.ok, 16), QIcon.Mode.Active)
        self.buttons["copy"].setIcon(done)
        self._copied_timer.start()
        return True

    # ---------- 鼠标：拖动 / 缩放 / 悬停 ----------
    def _edges_at(self, pos: QPoint) -> Qt.Edge:
        x, y, w, h = pos.x(), pos.y(), self.width(), self.height()
        edges = Qt.Edge(0)
        if y <= EDGE:
            edges |= Qt.Edge.TopEdge
        elif y >= h - EDGE:
            edges |= Qt.Edge.BottomEdge
        if x <= EDGE:
            edges |= Qt.Edge.LeftEdge
        elif x >= w - EDGE:
            edges |= Qt.Edge.RightEdge
        return edges

    @staticmethod
    def _cursor_for(edges: Qt.Edge) -> Qt.CursorShape:
        top_left = Qt.Edge.TopEdge | Qt.Edge.LeftEdge
        top_right = Qt.Edge.TopEdge | Qt.Edge.RightEdge
        bottom_left = Qt.Edge.BottomEdge | Qt.Edge.LeftEdge
        bottom_right = Qt.Edge.BottomEdge | Qt.Edge.RightEdge
        if edges in (top_left, bottom_right):
            return Qt.CursorShape.SizeFDiagCursor
        if edges in (top_right, bottom_left):
            return Qt.CursorShape.SizeBDiagCursor
        if edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge):
            return Qt.CursorShape.SizeHorCursor
        if edges & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge):
            return Qt.CursorShape.SizeVerCursor
        return Qt.CursorShape.ArrowCursor

    # 不用 startSystemMove / startSystemResize：系统的移动循环会吞掉鼠标松开，
    # Qt 以为左键还按着，之后指到标题栏按钮上就没有任何反应，直到再点一下
    def _press(self, pos: QPoint) -> None:
        edges = self._edges_at(pos)
        if edges:
            self._autofit = False                # 用户自己拖过：之后按用户的尺寸来
        self._drag = (self.mapToGlobal(pos), self.geometry(), edges)

    def _drag_to(self, point: QPoint) -> None:
        if self._drag is None:
            return
        start, rect, edges = self._drag
        delta = point - start
        if not edges:
            self.move(rect.topLeft() + delta)
            return
        left, top, right, bottom = (rect.left(), rect.top(),
                                    rect.left() + rect.width(), rect.top() + rect.height())
        if edges & Qt.Edge.LeftEdge:
            left = min(left + delta.x(), right - self.minimumWidth())
        elif edges & Qt.Edge.RightEdge:
            right = max(right + delta.x(), left + self.minimumWidth())
        if edges & Qt.Edge.TopEdge:
            top = min(top + delta.y(), bottom - self.minimumHeight())
        elif edges & Qt.Edge.BottomEdge:
            bottom = max(bottom + delta.y(), top + self.minimumHeight())
        self.setGeometry(left, top, right - left, bottom - top)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press(event.position().toPoint())

    def mouseMoveEvent(self, event) -> None:
        if self._drag is not None:
            self._drag_to(event.globalPosition().toPoint())
            return
        self.setCursor(self._cursor_for(self._edges_at(event.position().toPoint())))

    def mouseReleaseEvent(self, _event) -> None:
        self._drag = None

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.list.viewport():
            kind = event.type()
            if kind == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.MouseButton.LeftButton:   # type: ignore[attr-defined]
                    pos = self.mapFromGlobal(
                        event.globalPosition().toPoint())  # type: ignore[attr-defined]
                    self._press(pos)
                    return True
            elif kind == QEvent.Type.MouseMove:
                if self._drag is not None:
                    self._drag_to(event.globalPosition().toPoint())  # type: ignore[attr-defined]
                    return True
                self.list.viewport().setCursor(Qt.CursorShape.ArrowCursor)
            elif kind == QEvent.Type.MouseButtonRelease:
                self._drag = None
        return super().eventFilter(watched, event)

    def enterEvent(self, event) -> None:
        self._set_hovering(True)
        self._hover_timer.start()
        super().enterEvent(event)

    def _hover_check(self) -> None:
        """离开子控件之间也会触发 Leave：靠轮询指针位置判断是不是真的离开了。"""
        inside = self.frameGeometry().contains(QCursor.pos())
        if inside or self._panel is not None:
            return
        self._hover_timer.stop()
        self._set_hovering(False)

    def _set_hovering(self, on: bool) -> None:
        for button in self.buttons.values():
            button.setVisible(on)
            if on:
                button.raise_()

    # ---------- 齿轮面板 ----------
    def open_style_menu(self) -> None:
        if self._panel is not None:
            self._panel.close()
            return
        self._panel = StylePanel(self)
        self._panel.destroyed.connect(self._on_panel_closed)
        self._panel.adjustSize()
        self._place_panel()
        self._panel.show()
        self._mark_gear(True)

    def _on_panel_closed(self, *_args) -> None:
        self._panel = None
        if not self._closed:
            self._mark_gear(False)
            self._drop_stale_hover()

    def _mark_gear(self, open_: bool) -> None:
        """面板开着时齿轮保持按下的底色。"""
        gear = self.buttons["gear"]
        gear.setProperty("open", "true" if open_ else "false")
        gear.style().unpolish(gear)
        gear.style().polish(gear)
        gear.update()

    def _drop_stale_hover(self) -> None:
        """弹层抢走鼠标时按钮收不到离开事件，关掉弹层后高亮会卡在原地。"""
        for button in self.buttons.values():
            if not button.rect().contains(button.mapFromGlobal(QCursor.pos())):
                button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
                button.update()

    def _place_panel(self) -> None:
        """面板贴着窗口右上角往下放；屏幕底部放不下就翻到窗口上方。"""
        panel = self._panel
        if panel is None:
            return
        pw, ph = panel.width(), panel.height()
        px = self.x() + max(0, self.width() - pw - 6)
        py = self.y() + HEADER_H + 2
        screen = self.screen()
        bottom = screen.availableGeometry().bottom() if screen is not None else 1080
        if py + ph > bottom - 8:
            py = max(0, self.y() - ph - 6)
        panel.move(px, py)

    def style_edited(self) -> None:
        """面板改了样式：立刻生效，合并落盘。"""
        self.pin_style = self.pin_style.normalized()
        if self.stateless:
            self.pin_style.show_time = False
            self.pin_style.history_limit = 0
        self._apply_view()
        self._report_style_soon()

    # ---------- 生命周期 ----------
    @property
    def visible(self) -> bool:
        return self.isVisible()

    @property
    def closed(self) -> bool:
        return self._closed

    def close_window(self) -> None:
        """点 ×：历史一起清掉，窗口收掉，再通知界面（这个窗口只代表「刚才那几句」）。"""
        self.clear()
        self.destroy_window()
        if self.on_close is not None:
            try:
                self.on_close()
            except Exception as exc:            # noqa: BLE001
                log.info("固定窗口关闭回调失败：%s", exc)

    def destroy_window(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._report_timer.isActive():       # 拖完立刻关：最后一次尺寸也要记住
            self._report_timer.stop()
            self._closed = False
            self._report_style()
            self._closed = True
        if self._panel is not None:
            self._panel.close()
        self._hover_timer.stop()
        self.hide()
        self.deleteLater()


class StylePanel(QFrame):
    """右上角齿轮：与窗口同底色的浮层，改完立刻生效（Qt.Popup：点外面自动收起）。"""

    def __init__(self, pin: PinWindow) -> None:
        super().__init__(None, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.pin = pin
        view = pin.view
        t = view.tokens
        field = blend(view.bg, t.text, 0.07)
        self.setObjectName("PinPanel")
        self.setStyleSheet(
            f"#PinPanel {{ background: {view.bg}; border: 1px solid {view.outline};"
            f" border-radius: 10px; }}"
            f"#PinPanel QLabel {{ color: {t.text}; font-size: 12px; background: transparent; }}"
            f"#PinPanel QLabel[role='section'] {{ color: {t.dim}; font-size: 11px;"
            f" font-weight: {BOLD}; }}"
            f"#PinPanel QLabel[role='title'] {{ font-size: 13px; font-weight: {BOLD}; }}"
            f"#PinPanel QSpinBox {{ background: {field}; color: {t.text};"
            f" border: 1px solid {view.outline}; border-radius: 6px; padding: 2px 6px;"
            f" min-width: 64px; }}"
            f"#PinPanel QPushButton {{ color: {t.text}; background: {field};"
            f" border: 1px solid {view.outline}; border-radius: 7px; padding: 3px 10px;"
            f" font-size: 12px; }}"
            f"#PinPanel QPushButton:checked, #PinPanel QPushButton[kind='primary'] {{"
            f" background: {t.accent}; color: {t.accent_fg}; border-color: {t.accent}; }}"
            f"#PinPanel QPushButton[kind='ghost'] {{ background: transparent; border: 0;"
            f" color: {t.dim}; }}")
        style = pin.pin_style
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)
        title = QLabel(tr("窗口显示设置"), self)
        title.setProperty("role", "title")
        layout.addWidget(title)

        def section(text: str) -> QGridLayout:
            label = QLabel(text, self)
            label.setProperty("role", "section")
            layout.addSpacing(6)
            layout.addWidget(label)
            grid = QGridLayout()
            grid.setHorizontalSpacing(16)
            grid.setVerticalSpacing(6)
            grid.setColumnStretch(0, 1)
            layout.addLayout(grid)
            return grid

        def spin(low: int, high: int, step: int, value: int) -> SpinBox:
            box = SpinBox(self)
            box.setRange(low, high)
            box.setSingleStep(step)
            box.setValue(value)
            return box

        text_grid = section(tr("文字"))
        text_grid.addWidget(QLabel(tr("字号"), self), 0, 0)
        self.size_box = spin(8, 32, 1, style.font_size)
        self.size_box.valueChanged.connect(lambda v: self._set("font_size", int(v)))
        text_grid.addWidget(self.size_box, 0, 1)
        text_grid.addWidget(QLabel(tr("行高像素"), self), 1, 0)
        self.line_box = spin(12, 64, 1, style.line_height)
        self.line_box.valueChanged.connect(lambda v: self._set("line_height", int(v)))
        text_grid.addWidget(self.line_box, 1, 1)

        win_grid = section(tr("窗口"))
        win_grid.addWidget(QLabel(tr("透明度"), self), 0, 0)
        self.alpha = QSlider(Qt.Orientation.Horizontal, self)
        self.alpha.setRange(0, 100)
        self.alpha.setFixedWidth(132)
        self.alpha.setValue(round((1 - style.opacity) * 100))
        self.alpha.valueChanged.connect(
            lambda v: self._set("opacity", round(1 - v / 100, 2)))
        win_grid.addWidget(self.alpha, 0, 1)
        win_grid.addWidget(QLabel(tr("配色"), self), 1, 0)
        seg = QHBoxLayout()
        seg.setSpacing(4)
        self.theme_group = QButtonGroup(self)
        self.theme_buttons: dict[str, QPushButton] = {}
        for value, text in (("auto", "自动"), ("dark", "深色"), ("light", "浅色")):
            button = QPushButton(tr(text), self)
            button.setCheckable(True)
            button.setChecked(style.theme == value)
            button.clicked.connect(lambda _c=False, v=value: self._set("theme", v))
            self.theme_group.addButton(button)
            self.theme_buttons[value] = button
            seg.addWidget(button)
        win_grid.addLayout(seg, 1, 1)

        self.bar_switch = ToggleSwitch(tr("显示滚动条"), self)
        self.bar_switch.setChecked(style.show_scrollbar)
        self.bar_switch.toggled.connect(lambda on: self._set("show_scrollbar", bool(on)))
        layout.addSpacing(6)
        layout.addWidget(self.bar_switch)
        self.time_switch: ToggleSwitch | None = None
        self.name_switch: ToggleSwitch | None = None
        self.lang_switch: ToggleSwitch | None = None
        self.color_switch: ToggleSwitch | None = None
        self.hist_box: SpinBox | None = None
        if not pin.stateless:
            self.time_switch = ToggleSwitch(tr("显示时间戳"), self)
            self.time_switch.setChecked(style.show_time)
            self.time_switch.toggled.connect(lambda on: self._set("show_time", bool(on)))
            layout.addWidget(self.time_switch)
            self.name_switch = ToggleSwitch(tr("显示说话人"), self)
            self.name_switch.setChecked(style.show_speaker)
            self.name_switch.toggled.connect(lambda on: self._set("show_speaker", bool(on)))
            layout.addWidget(self.name_switch)
            self.lang_switch = ToggleSwitch(tr("说话人前标语言"), self)
            self.lang_switch.setChecked(style.show_lang)
            self.lang_switch.toggled.connect(lambda on: self._set("show_lang", bool(on)))
            layout.addWidget(self.lang_switch)
            self.color_switch = ToggleSwitch(tr("文字用说话人的颜色"), self)
            self.color_switch.setChecked(style.color_text)
            self.color_switch.toggled.connect(lambda on: self._set("color_text", bool(on)))
            layout.addWidget(self.color_switch)
            hist = section(tr("历史"))
            hist.addWidget(QLabel(tr("保留条数"), self), 0, 0)
            self.hist_box = spin(0, 5000, 50, style.history_limit)
            self.hist_box.setSpecialValueText(tr("无限"))
            self.hist_box.valueChanged.connect(lambda v: self._set("history_limit", int(v)))
            hist.addWidget(self.hist_box, 0, 1)

        foot = QHBoxLayout()
        reset = QPushButton(tr("恢复默认"), self)
        reset.setProperty("kind", "ghost")
        reset.clicked.connect(self._reset)
        done = QPushButton(tr("完成"), self)
        done.setProperty("kind", "primary")
        done.clicked.connect(self.close)
        foot.addWidget(reset)
        foot.addStretch(1)
        foot.addWidget(done)
        layout.addSpacing(10)
        layout.addLayout(foot)

    def _set(self, name: str, value: object) -> None:
        setattr(self.pin.pin_style, name, value)
        self.pin.style_edited()

    def _reset(self) -> None:
        fresh = PinStyle(width=self.pin.width(), height=self.pin.height())
        for name in ("font_size", "line_height", "opacity", "theme", "show_scrollbar"):
            setattr(self.pin.pin_style, name, getattr(fresh, name))
        if not self.pin.stateless:
            self.pin.pin_style.show_time = fresh.show_time
            self.pin.pin_style.show_speaker = fresh.show_speaker
            self.pin.pin_style.show_lang = fresh.show_lang
            self.pin.pin_style.color_text = fresh.color_text
            self.pin.pin_style.history_limit = fresh.history_limit
        widgets = (self.size_box, self.line_box, self.alpha, self.bar_switch,
                   self.time_switch, self.name_switch, self.lang_switch, self.color_switch,
                   self.hist_box)
        for widget in widgets:
            if widget is not None:
                widget.blockSignals(True)
        self.size_box.setValue(fresh.font_size)
        self.line_box.setValue(fresh.line_height)
        self.alpha.setValue(round((1 - fresh.opacity) * 100))
        self.bar_switch.setChecked(fresh.show_scrollbar)
        if self.time_switch is not None:
            self.time_switch.setChecked(fresh.show_time)
        if self.name_switch is not None:
            self.name_switch.setChecked(fresh.show_speaker)
        if self.lang_switch is not None:
            self.lang_switch.setChecked(fresh.show_lang)
        if self.color_switch is not None:
            self.color_switch.setChecked(fresh.color_text)
        if self.hist_box is not None:
            self.hist_box.setValue(fresh.history_limit)
        self.theme_buttons[fresh.theme].setChecked(True)
        for widget in widgets:
            if widget is not None:
                widget.blockSignals(False)
        self.pin.style_edited()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

