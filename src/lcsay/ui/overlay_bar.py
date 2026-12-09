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

from PySide6.QtCore import QObject, QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QMenu, QWidget

from ..i18n import tr
from ..ui_common import _OVERLAY_HOLD_S, phase_status
from .context import AppContext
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


def paint_capsule(painter: QPainter, tokens: Tokens, size: str, caption: tuple[str, str],
                  status: str, level: float, bands: Sequence[float]) -> None:
    """画一条胶囊（逻辑尺寸见 `SIZES`）。桌面悬浮条与 VR 悬浮条共用这一份。"""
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
    painter.setBrush(QColor(t.accent if level > DOT_LEVEL else t.dim))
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

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 1))
        painter.end()

    def mousePressEvent(self, event) -> None:
        self.bar.popup_menu(event.globalPosition().toPoint())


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
        self._draft = ""                        # 半句译文（边说边翻）
        self._status = "监听中"                 # msgid；绘制时才 tr
        self._level = 0.0
        self._bands = SILENT                    # 画着的频谱柱：回落比声音慢
        self.capsule = _Capsule(self)
        self.grip = _Grip(self)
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
            self._place()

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
    def _place(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.geometry()
        x = area.x() + (area.width() - self.width) // 2
        y = area.y() + area.height() - self.height - self.gap
        self.capsule.move(x, y)
        # 热区贴胶囊右端（往里缩 2 px，别贴到圆角外面）
        self.grip.move(x + self.width - GRIP_W - 2, y)

    def show(self, text: str | None = None) -> None:
        if text is not None and text != self._status:
            self._status = text
            self.capsule.update()
        if self._visible:
            return
        self._visible = True
        self._place()
        self.capsule.show()
        self.grip.show()
        self.grip.raise_()

    def hide(self) -> None:
        if self._visible:
            self.capsule.hide()
            self.grip.hide()
            self._visible = False
        self._caption = ("", "")
        self._draft = ""
        self._level = 0.0
        self._bands = SILENT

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

    def set_draft(self, text: str) -> None:
        """半句译文：有它的时候条上显示译文，不显示原文。"""
        self._draft = text.strip()
        if self._draft:
            self.set_caption(self._draft, "", draft=True)

    def set_caption(self, stable: str, tentative: str = "", draft: bool = False) -> None:
        caption = ((stable or "").strip(), (tentative or "").strip())
        if not caption[0] and not caption[1]:
            self._draft = ""
        elif self._draft and not draft:
            return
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
                      self._level, self._bands)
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
        for window in (self.grip, self.capsule):
            window.close()
            window.deleteLater()


class OverlayDriver(QObject):
    """按引擎状态与设置驱动悬浮条。"""

    def __init__(self, ctx: AppContext, on_open_settings: Callable[[], None],
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._idle_since: float | None = None
        self.bar = OverlayBar(self._tokens(), ctx.settings.overlay_size,
                              ctx.settings.overlay_opacity, ctx.settings.overlay_gap,
                              on_open_settings=on_open_settings,
                              on_disable=self._disable, parent=self)
        self._closed = False
        ctx.bridge.state.connect(self.on_state)
        ctx.bridge.engine_event.connect(self._on_event)
        ctx.theme_changed.connect(self._on_theme)
        ctx.saved.connect(self.apply_style)

    def _on_theme(self, _tokens: Tokens) -> None:
        self.apply_style()

    def _tokens(self) -> Tokens:
        mode = (self.ctx.settings.overlay_theme or "auto").lower()
        return self.ctx.tokens if mode == "auto" else tokens_for(mode)

    def apply_style(self) -> None:
        if self._closed:
            return
        s = self.ctx.settings
        self.bar.configure_style(tokens=self._tokens(), size=s.overlay_size,
                                 opacity=s.overlay_opacity, gap=s.overlay_gap)
        if not s.overlay_enabled:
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
        if name == "caption" and self.ctx.settings.overlay_enabled:
            data = payload if isinstance(payload, dict) else {}
            if data.get("final"):
                self.bar.set_draft("")
            self.bar.set_caption(str(data.get("stable") or ""), str(data.get("tentative") or ""))
        elif name == "partial_translation" and self.ctx.settings.overlay_enabled:
            data = payload if isinstance(payload, dict) else {}
            if data.get("channel") == "mic":
                self.bar.set_draft(str(data.get("dst") or ""))

    def on_state(self, state: dict) -> None:
        if self._closed:
            return
        s = self.ctx.settings
        phase = state.get("phase")
        if not s.overlay_enabled:
            self._idle_since = None
            if self.bar.visible:
                self.bar.hide()
            return
        if phase in ("recording", "finalizing"):
            self._idle_since = None
            loading = bool(self.ctx.models is not None and self.ctx.models.loading)
            self.bar.show(phase_status(state, loading)[0])
            recording = phase == "recording"    # 收尾时麦克风已经关了，别停在最后一帧
            self.bar.set_audio(float(state.get("level") or 0.0) if recording else 0.0,
                               state.get("spectrum") if recording else None)
        elif self.bar.visible:
            # 句与句之间多留一会儿再收：短句连读时根本不闪
            now = time.monotonic()
            if self._idle_since is None:
                self._idle_since = now
            elif now - self._idle_since >= _OVERLAY_HOLD_S:
                self.bar.hide()
                self._idle_since = None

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
