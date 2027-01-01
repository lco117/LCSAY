"""桌面悬浮条：屏幕底部一条小胶囊，显示实时字幕与输入电平。

设计目标就两个字：**不碍事**。
- 单行：`● [已确认]还在猜            ▁▃▅`，没有第二行、没有标题栏（右端波形和首页同一套）
- 圆角：整窗透明背景，只画一个胶囊
- 鼠标穿透：`WindowTransparentForInput`，点不到，不挡游戏
- 右端 20 px 是另一个**不穿透**的小窗：专门接右键 / 左键菜单
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence

from PySide6.QtCore import QObject, QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QMenu, QWidget

from ..i18n import tr
from ..quiet import NewText
from ..ui_common import _OVERLAY_HOLD_S, OVERLAY_NOTE_S, phase_status
from .context import AppContext
from .screens import ScreenKeeper
from .theme import Tokens, tokens_for
from .widgets.indicators import SILENT, bands_moved, paint_level_bars, smooth_bands

# 尺寸档：宽、高、字幕字号（pt → 这里按 px 放大 4/3）、内边距、波形总宽
SIZES = {
    "small": {"w": 380, "h": 30, "font": 11, "pad": 11, "meter": 64},
    "medium": {"w": 480, "h": 34, "font": 12, "pad": 13, "meter": 82},
    "large": {"w": 620, "h": 40, "font": 13, "pad": 16, "meter": 104},
}
DOT_LEVEL = 0.03             # 输入电平过了这个值，左边的小圆点点亮
GRIP_W = 20

_FLAGS = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
          | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
          | Qt.WindowType.NoDropShadowWindowHint)


def fit_caption(metrics: QFontMetricsF, stable: str, tentative: str,
                avail: float) -> tuple[str, str]:
    """一行放下「已确认 + 还在猜」：先丢猜测的尾巴，再丢确认部分的头（前面补 …）。"""
    prefix = ""
    while metrics.horizontalAdvance(prefix + stable + tentative) > avail:
        if tentative:
            tentative = tentative[:-1]
        elif stable:
            stable = stable[1:]
            prefix = "…"
        else:
            break
    return prefix + stable, tentative


def caption_font(size: str, delta: int = 0) -> QFont:
    font = QFont()
    font.setPixelSize(round((int(SIZES[size]["font"]) + delta) * 4 / 3))
    return font


LOADED_S = 1.0               # 模型加载好了，绿点多留这么久再收
LOAD_FAILED_S = 5.0


def paint_capsule(painter: QPainter, tokens: Tokens, size: str, caption: tuple[str, str],
                  status: str, level: float, bands: Sequence[float], dot: str = "") -> None:
    """画一条胶囊（逻辑尺寸见 `SIZES`）。桌面悬浮条与 VR 悬浮条共用这一份。

    `dot`：小圆点固定用哪种颜色（Tokens 的字段名），空着就跟输入电平走。
    """
    t = tokens
    spec = SIZES[size]
    w, h = float(spec["w"]), float(spec["h"])
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    # 胶囊底 + 一圈细边
    painter.setPen(QPen(QColor(t.border), 1))
    painter.setBrush(QColor(t.surface))
    painter.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), h / 2, h / 2)

    pad = int(spec["pad"])
    cy = h / 2
    meter_w = int(spec["meter"])
    meter_h = h - 2 * max(7, int(h) // 5)
    meter_x0 = w - pad - meter_w
    # 小圆点：有输入电平就是 accent，安静时是灰
    dot_r = max(3, int(h) // 10)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(getattr(t, dot) if dot
                            else t.accent if level > DOT_LEVEL else t.dim))
    painter.drawEllipse(QRectF(pad, cy - dot_r, dot_r * 2, dot_r * 2))

    text_x0 = pad + dot_r * 2 + 9
    text_box = QRectF(text_x0, 0, max(24.0, meter_x0 - 10 - text_x0), h)
    align = int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
    stable, tentative = caption
    if stable or tentative:
        font = caption_font(size)
        metrics = QFontMetricsF(font)
        shown, guess = fit_caption(metrics, stable, tentative, text_box.width())
        painter.setFont(font)
        painter.setPen(QColor(t.text))
        painter.drawText(text_box, align, shown)
        painter.setPen(QColor(t.dim))
        offset = metrics.horizontalAdvance(shown)
        painter.drawText(text_box.adjusted(offset, 0, 0, 0), align, guess)
    else:
        painter.setFont(caption_font(size, -1))
        painter.setPen(QColor(t.dim))
        painter.drawText(text_box, align, tr(status or ""))

    # 波形：条宽与间距沿用首页的 4 : 3
    count = len(SILENT)
    unit = meter_w / (count * 4 + (count - 1) * 3)
    area = QRectF(meter_x0, cy - meter_h / 2, meter_w, meter_h)
    paint_level_bars(painter, area, bands, t, unit * 4, unit * 3)


class _Capsule(QWidget):
    """胶囊本体：整窗鼠标穿透。"""

    def __init__(self, bar: OverlayBar) -> None:
        super().__init__(None, _FLAGS | Qt.WindowType.WindowTransparentForInput)
        self.bar = bar
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowTitle("LCSAY overlay")
        ScreenKeeper(self, bar.place)

    def paintEvent(self, _event) -> None:
        self.bar.paint(self)


class _Grip(QWidget):
    """右端热区：几乎全透明（alpha=1，Windows 才会把点击交给它），接菜单。"""

    def __init__(self, bar: OverlayBar) -> None:
        super().__init__(None, _FLAGS)
        self.bar = bar
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        ScreenKeeper(self, bar.place)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 1))
        painter.end()

    def mousePressEvent(self, event) -> None:
        self.bar.popup_menu(event.globalPosition().toPoint())


HISTORY_ROW_H = 44
HISTORY_GAP = 6
HISTORY_FADE_S = 2.0         # 到期前最后这么久淡出


def paint_history(painter: QPainter, tokens: Tokens, width: float,
                  rows: Sequence[tuple[str, str, float]]) -> None:
    """画几条「译文 + 原文」小条，rows 从旧到新，每条带自己的透明度（0~1）。"""
    t = tokens
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    font = QFont()
    font.setPixelSize(16)
    small = QFont()
    small.setPixelSize(12)
    align = int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
    for i, (src, dst, alpha) in enumerate(rows):
        y = i * (HISTORY_ROW_H + HISTORY_GAP)
        painter.setOpacity(max(0.0, min(1.0, alpha)))
        painter.setPen(QPen(QColor(t.border), 1))
        painter.setBrush(QColor(t.surface))
        painter.drawRoundedRect(QRectF(0.5, y + 0.5, width - 1, HISTORY_ROW_H - 1), 12, 12)
        top, bottom = (dst, src) if dst else (src, "")
        box = QRectF(14, y + 3, width - 28, 22)
        painter.setFont(font)
        painter.setPen(QColor(t.text))
        painter.drawText(box, align, QFontMetricsF(font).elidedText(
            top, Qt.TextElideMode.ElideRight, box.width()))
        if bottom:
            box = QRectF(14, y + 24, width - 28, 17)
            painter.setFont(small)
            painter.setPen(QColor(t.dim))
            painter.drawText(box, align, QFontMetricsF(small).elidedText(
                bottom, Qt.TextElideMode.ElideRight, box.width()))
    painter.setOpacity(1.0)


class _History(QWidget):
    """胶囊上方的最近几句：整窗鼠标穿透，到期自己淡出。"""

    def __init__(self, bar: OverlayBar) -> None:
        super().__init__(None, _FLAGS | Qt.WindowType.WindowTransparentForInput)
        self.bar = bar
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowTitle("LCSAY overlay history")
        ScreenKeeper(self)                     # 位置由 _history_tick 一直在摆

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        paint_history(painter, self.bar.tokens, float(self.width()), self.bar.history_rows())
        painter.end()


class OverlayBar(QObject):
    """底部悬浮胶囊。只在主线程里调。"""

    def __init__(self, tokens: Tokens, size: str = "medium", opacity: float = 0.92,
                 gap: int = 64, on_open_settings: Callable[[], None] | None = None,
                 on_disable: Callable[[], None] | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.tokens = tokens
        self.size = size if size in SIZES else "medium"
        self.opacity = max(0.3, min(1.0, float(opacity)))
        self.gap = int(gap)
        self._on_open_settings = on_open_settings
        self._on_disable = on_disable
        self._visible = False
        self._caption = ("", "")
        self._status = "监听中"                 # msgid；绘制时才 tr
        self._dot = ""                          # 圆点的固定颜色；空 = 跟输入电平走
        self._level = 0.0
        self._bands = SILENT                    # 画着的频谱柱：回落比声音慢
        self.capsule = _Capsule(self)
        self.grip = _Grip(self)
        # 最近几句（只有我自己说的）：(原文, 译文, 说完的时刻)
        self.history_on = False
        self.history_count = 2
        self.history_hold_s = 10.0
        self._history: list[tuple[str, str, float]] = []
        self.history_win = _History(self)
        self._history_timer = QTimer(self)
        self._history_timer.setInterval(120)
        self._history_timer.timeout.connect(self._history_tick)
        self._apply_geometry()

    # ---------- 配置 ----------
    @property
    def spec(self) -> dict:
        return SIZES[self.size]

    @property
    def width(self) -> int:
        return int(self.spec["w"])

    @property
    def height(self) -> int:
        return int(self.spec["h"])

    def _apply_geometry(self) -> None:
        self.capsule.setFixedSize(self.width, self.height)
        self.grip.setFixedSize(GRIP_W, self.height)
        for window in (self.capsule, self.grip):
            window.setWindowOpacity(self.opacity)
        if self._visible:
            self.place()

    def configure_style(self, tokens: Tokens | None = None, size: str | None = None,
                        opacity: float | None = None, gap: int | None = None) -> None:
        """换主题 / 换尺寸 / 换透明度 / 换间距：运行中调用立刻生效。"""
        if tokens is not None:
            self.tokens = tokens
        if size is not None and size in SIZES:
            self.size = size
        if opacity is not None:
            self.opacity = max(0.3, min(1.0, float(opacity)))
        if gap is not None:
            self.gap = int(gap)
        self._apply_geometry()
        self.capsule.update()

    # ---------- 位置 / 显隐 ----------
    def _capsule_pos(self) -> QPoint | None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return None
        area = screen.geometry()
        return QPoint(area.x() + (area.width() - self.width) // 2,
                      area.y() + area.height() - self.height - self.gap)

    # ---------- 最近几句 ----------
    def configure_history(self, on: bool, count: int, hold_s: float) -> None:
        self.history_on = bool(on)
        self.history_count = max(1, min(5, int(count)))
        self.history_hold_s = max(3.0, min(60.0, float(hold_s)))
        if not self.history_on:
            self._history.clear()
        self._history = self._history[-self.history_count:]
        self._history_tick()

    def add_history(self, src: str, dst: str, now: float | None = None) -> None:
        src, dst = (src or "").strip(), (dst or "").strip()
        if not self.history_on or not (src or dst):
            return
        stamp = time.monotonic() if now is None else now
        self._history = [*self._history, (src, dst, stamp)][-self.history_count:]
        self._history_tick(stamp)

    def history_rows(self, now: float | None = None) -> list[tuple[str, str, float]]:
        """还没到期的几条，附上透明度：越旧越淡，最后两秒渐隐。"""
        now = time.monotonic() if now is None else now
        live = [h for h in self._history if now - h[2] < self.history_hold_s]
        rows = []
        for index, (src, dst, at) in enumerate(live):
            newest = index == len(live) - 1
            fade = min(1.0, (self.history_hold_s - (now - at)) / HISTORY_FADE_S)
            rows.append((src, dst, fade * (0.92 if newest else 0.6)))
        return rows

    def _history_tick(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self._history = [h for h in self._history if now - h[2] < self.history_hold_s]
        origin = self._capsule_pos()
        if not self.history_on or not self._history or origin is None:
            self._history_timer.stop()
            if self.history_win.isVisible():
                self.history_win.repaint()          # 先擦掉旧的几句，再显示时不会闪出来
            self.history_win.hide()
            return
        count = len(self._history)
        height = count * HISTORY_ROW_H + (count - 1) * HISTORY_GAP
        self.history_win.setFixedSize(self.width, height)
        self.history_win.move(origin.x(), origin.y() - 8 - height)
        self.history_win.setWindowOpacity(self.opacity)
        if not self.history_win.isVisible():
            self.history_win.show()
        self.history_win.update()
        if not self._history_timer.isActive():
            self._history_timer.start()

    def place(self) -> None:
        origin = self._capsule_pos()
        if origin is None:
            return
        x, y = origin.x(), origin.y()
        self.capsule.move(x, y)
        # 热区贴胶囊右端（往里缩 2 px，别贴到圆角外面）
        self.grip.move(x + self.width - GRIP_W - 2, y)

    def show(self, text: str | None = None, dot: str = "") -> None:
        if text is not None and (text, dot) != (self._status, self._dot):
            self._status, self._dot = text, dot
            self.capsule.update()
        if self._visible:
            return
        self._visible = True
        self.place()
        self.capsule.show()
        self.grip.show()
        self.grip.raise_()

    def hide(self) -> None:
        self._caption = ("", "")
        self._level = 0.0
        self._bands = SILENT
        if self._visible:
            self.capsule.repaint()              # 系统留着最后一帧：别把上一句带到下次显示
            self.capsule.hide()
            self.grip.hide()
            self._visible = False

    @property
    def visible(self) -> bool:
        return self._visible

    # ---------- 内容 ----------
    def set_audio(self, level: float, bands: Sequence[float] | None) -> None:
        """`level` 只决定左边那颗小圆点亮不亮，柱子画 `bands`。"""
        level = max(0.0, min(1.0, float(level)))
        shown = smooth_bands(self._bands, bands)
        lit_changed = (level > DOT_LEVEL) != (self._level > DOT_LEVEL)
        self._level = level
        if lit_changed or bands_moved(self._bands, shown):
            self._bands = shown
            self.capsule.update()

    def set_caption(self, stable: str, tentative: str = "") -> None:
        caption = ((stable or "").strip(), (tentative or "").strip())
        if caption == self._caption:
            return
        self._caption = caption
        if not self._visible:
            self.show()
        self.capsule.update()

    # ---------- 绘制 ----------
    def paint(self, widget: QWidget) -> None:
        painter = QPainter(widget)
        paint_capsule(painter, self.tokens, self.size, self._caption, self._status,
                      self._level, self._bands, self._dot)
        painter.end()

    # ---------- 菜单 ----------
    def popup_menu(self, pos: QPoint | None = None) -> None:
        """打开设置 / 关闭悬浮栏 / 隐藏这一条。关闭只改显示开关，录音与发送一概不动。"""
        menu = QMenu()
        if self._on_open_settings is not None:
            menu.addAction(tr("打开设置…"), self._on_open_settings)
            menu.addSeparator()
        menu.addAction(tr("关闭悬浮栏（不影响录音与发送）"), self._disable)
        menu.addAction(tr("隐藏这一条（下次说话再出来）"), self.hide)
        menu.exec(pos if pos is not None else self.grip.mapToGlobal(QPoint(0, 0)))

    def _disable(self) -> None:
        if self._on_disable is not None:
            self._on_disable()
        self.hide()

    def close(self) -> None:
        self._history_timer.stop()
        for window in (self.grip, self.capsule, self.history_win):
            window.close()
            window.deleteLater()


class AutoHide:
    """「很久没有新的文字就收起悬浮条」：桌面和 VR 悬浮条共用这一份规则。"""

    def __init__(self, ctx: AppContext, clock: Callable[[], float]) -> None:
        self.ctx = ctx
        self.clock = clock
        self._text = NewText(clock())
        self._was_recording = False

    def heard(self, text: str, final: bool = False) -> bool:
        """识别出了这些字；返回是不是新的字（收起来之后，只有新的字才让它回来）。"""
        return self._text.put(text, self.clock(), final)

    def restart(self) -> None:
        self._text.restart(self.clock())

    def away(self, phase: object) -> bool:
        """每次引擎状态来了都要问一次：现在该不该收着。"""
        s = self.ctx.settings
        started = phase == "recording" and not self._was_recording
        self._was_recording = phase == "recording"
        if started or not s.overlay_autohide:   # 刚打开这个开关的话，从现在起算
            self.restart()
        return (phase in ("recording", "finalizing")
                and self._text.quiet_for(self.clock()) >= float(s.overlay_autohide_s))


def overlay_tokens(ctx: AppContext) -> Tokens:
    """悬浮条用哪套颜色：跟随主界面，或者固定深色 / 浅色。"""
    mode = (ctx.settings.overlay_theme or "auto").lower()
    return ctx.tokens if mode == "auto" else tokens_for(mode)


class OverlayDriver(QObject):
    """按引擎状态与设置驱动悬浮条。"""

    def __init__(self, ctx: AppContext, on_open_settings: Callable[[], None],
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._idle_since: float | None = None
        self.autohide = AutoHide(ctx, time.monotonic)
        self._was_loading = False
        self.bar = OverlayBar(self._tokens(), ctx.settings.overlay_size,
                              ctx.settings.overlay_opacity, ctx.settings.overlay_gap,
                              on_open_settings=on_open_settings,
                              on_disable=self._disable, parent=self)
        self._closed = False
        s = ctx.settings
        self.bar.configure_history(self.wanted and s.overlay_history,
                                   s.overlay_history_count, s.overlay_history_s)
        ctx.bridge.state.connect(self.on_state)
        ctx.bridge.engine_event.connect(self._on_event)
        ctx.theme_changed.connect(self._on_theme)
        ctx.saved.connect(self.apply_style)

    @property
    def wanted(self) -> bool:
        """边说边粘贴时换成能拖能点的那一条（`dictation_window`），这条不出来。"""
        s = self.ctx.settings
        return bool(s.overlay_enabled and not s.dictation_paste)

    def _on_theme(self, _tokens: Tokens) -> None:
        self.apply_style()

    def _tokens(self) -> Tokens:
        return overlay_tokens(self.ctx)

    def apply_style(self) -> None:
        if self._closed:
            return
        s = self.ctx.settings
        self.bar.configure_style(tokens=self._tokens(), size=s.overlay_size,
                                 opacity=s.overlay_opacity, gap=s.overlay_gap)
        self.bar.configure_history(self.wanted and s.overlay_history,
                                   s.overlay_history_count, s.overlay_history_s)
        if not self.wanted:
            self.bar.hide()

    def _disable(self) -> None:
        """右键菜单「关闭悬浮栏」：只改显示开关，其余链路一概不动。"""
        self.ctx.settings.overlay_enabled = False
        self.ctx.schedule_save()
        self.ctx.flash("悬浮条已关闭（「发送与悬浮条」页可重新打开）")
        self.ctx.settings_changed.emit("overlay_enabled")

    def _on_event(self, name: str, payload: object) -> None:
        if self._closed:
            return
        if name == "caption" and self.wanted:
            data = payload if isinstance(payload, dict) else {}
            stable, tentative = str(data.get("stable") or ""), str(data.get("tentative") or "")
            fresh = self.autohide.heard(stable + tentative, bool(data.get("final")))
            if fresh or self.bar.visible:       # 已经收起来了：同一句又认了一遍，别再冒出来
                self.bar.set_caption(stable, tentative)
        elif (name == "published" and self.wanted
              and isinstance(payload, dict) and payload.get("channel", "mic") == "mic"):
            self.autohide.restart()             # 关了实时字幕的人只有这里才出字
            self.bar.add_history(str(payload.get("src") or ""), str(payload.get("dst") or ""))
        elif name == "overlay_note" and self.wanted:
            data = payload if isinstance(payload, dict) else {}
            self.bar.set_caption(str(data.get("text") or ""))
            self.autohide.restart()
            self._idle_since = time.monotonic() + OVERLAY_NOTE_S

    def on_state(self, state: dict) -> None:
        if self._closed:
            return
        phase = state.get("phase")
        if not self.wanted:
            self._idle_since = None
            self._was_loading = False
            if self.bar.visible:
                self.bar.hide()
            return
        if self.autohide.away(phase):
            self._idle_since = None
            if self.bar.visible:
                self.bar.hide()
        elif phase in ("recording", "finalizing"):
            self._idle_since = None
            self._was_loading = False
            self.bar.show(phase_status(state)[0])
            recording = phase == "recording"    # 收尾时麦克风已经关了，别停在最后一帧
            self.bar.set_audio(float(state.get("level") or 0.0) if recording else 0.0,
                               state.get("spectrum") if recording else None)
        elif phase == "loading" or (self.ctx.models is not None and self.ctx.models.loading):
            self._idle_since = None
            if not self._was_loading:           # 只叫出来一次：中途点了「隐藏这一条」就别再冒出来
                self._was_loading = True
                self.bar.show(tr("加载模型…"), "warn")
        elif self._was_loading:
            self._was_loading = False
            self._loaded(str(phase))
        elif self.bar.visible:
            # 句与句之间多留一会儿再收：短句连读时根本不闪
            now = time.monotonic()
            if self._idle_since is None:
                self._idle_since = now
            elif now - self._idle_since >= _OVERLAY_HOLD_S:
                self.bar.hide()
                self._idle_since = None

    def _loaded(self, phase: str) -> None:
        """加载结束：说一声结果再收起，失败的多留一会儿。"""
        done = {"ready": ("就绪", "ok", LOADED_S), "error": ("加载失败", "danger", LOAD_FAILED_S)}
        if self.bar.visible and phase in done:
            text, dot, stay = done[phase]
            self.bar.show(tr(text), dot)
            self._idle_since = time.monotonic() + stay

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        ctx = self.ctx
        for signal, slot in ((ctx.bridge.state, self.on_state),
                             (ctx.bridge.engine_event, self._on_event),
                             (ctx.theme_changed, self._on_theme),
                             (ctx.saved, self.apply_style)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self.bar.close()
