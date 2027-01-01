"""底部悬浮条的另一种样子：打开「边说边粘贴」后，同一条变成能拖、能点的。

麦克风按钮、正在说的字、齿轮（展开和语音输入有关的设置）、×（停止边说边粘贴），一直留着。整个窗口不接焦点：
点它的时候，光标还留在正在打字的窗口里，字才贴得过去。所以里面不放要敲键盘的输入框。

平时那条鼠标穿透的在 `overlay_bar`；两条不会同时出来，都归「显示底部悬浮条」管。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence

from PySide6.QtCore import QObject, QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..engine import PHASE_FINALIZING, PHASE_RECORDING
from ..hotkey import format_hotkey
from ..i18n import tr
from ..ui_common import (
    OVERLAY_NOTE_S,
    OVERLAY_SIZE_LABELS,
    OVERLAY_THEME_LABELS,
    phase_status,
)
from . import icons, pin_window  # noqa: F401  (齿轮图标是 pin_window 登记的)
from .context import AppContext
from .forms import FormBuilder
from .overlay_bar import SIZES, caption_font, fit_caption, overlay_tokens
from .screens import ScreenKeeper
from .theme import Tokens
from .widgets.indicators import SILENT, bands_moved, paint_level_bars, smooth_bands
from .widgets.segment_row import SegmentRow
from .widgets.stop_picker import StopPicker

MIN_W = 440                 # 小号悬浮条只有 380 宽，放不下按钮和提示
BAR_H = 46
GAP = 6                     # 小条和设置面板之间
METER_W, METER_H = 58, 16
#: 这几项在设置页和齿轮里都能改，改了互相跟着变
SHARED_KEYS = ("dictation_same_window", "dictation_autostop", "dictation_autostop_s",
               "dictation_hotkey", "osc_enabled", "overlay_size", "overlay_theme")


def bar_width(size: str) -> int:
    return max(MIN_W, int(SIZES[size]["w"]))


class SpokenLine(QWidget):
    """一行字：已经定下来的 + 还在猜的，没有字时写状态；右边是音量条。"""

    def __init__(self, parent: QWidget, tokens: Tokens) -> None:
        super().__init__(parent)
        self.tokens = tokens
        self.size_name = "medium"
        self.caption = ("", "")
        self.status = ""
        self.bands: tuple[float, ...] = SILENT

    def set_text(self, caption: tuple[str, str], status: str) -> None:
        if (caption, status) != (self.caption, self.status):
            self.caption, self.status = caption, status
            self.update()

    def set_bands(self, bands: Sequence[float] | None) -> None:
        shown = smooth_bands(self.bands, bands)
        if bands_moved(self.bands, shown):
            self.bands = shown
            self.update()

    def paintEvent(self, _event) -> None:
        t = self.tokens
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        room = QRectF(0, 0, max(24.0, self.width() - METER_W - 10.0), self.height())
        align = int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        if any(self.caption):
            font = caption_font(self.size_name)
            metrics = QFontMetricsF(font)
            shown, guess = fit_caption(metrics, *self.caption, room.width())
            painter.setFont(font)
            painter.setPen(QColor(t.text))
            painter.drawText(room, align, shown)
            painter.setPen(QColor(t.dim))
            painter.drawText(room.adjusted(metrics.horizontalAdvance(shown), 0, 0, 0),
                             align, guess)
        else:
            font = caption_font(self.size_name, -2)
            painter.setFont(font)
            painter.setPen(QColor(t.dim))
            painter.drawText(room, align, QFontMetricsF(font).elidedText(
                self.status, Qt.TextElideMode.ElideRight, room.width()))
        unit = METER_W / (len(SILENT) * 4 + (len(SILENT) - 1) * 3)
        area = QRectF(self.width() - METER_W, (self.height() - METER_H) / 2, METER_W, METER_H)
        paint_level_bars(painter, area, self.bands, t, unit * 4, unit * 3)
        painter.end()


class DictationWindow(QWidget):
    closed = Signal()
    #: 拖完了：小条左上角在哪
    moved = Signal(QPoint)

    def __init__(self, ctx: AppContext, origin: QPoint) -> None:
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.ctx = ctx
        self.origin = QPoint(origin)            # 小条左上角；面板朝哪边展开都不挪它
        self._grab: QPoint | None = None
        self._recording: bool | None = None     # None：图标还没按现在的主题画过
        self.setWindowTitle("LCSAY overlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(GAP)
        self._build_bar()
        self._build_panel()
        self.apply_style()
        self.sync_panel()
        ScreenKeeper(self, self.place)

    # ---------- 搭界面 ----------
    def _build_bar(self) -> None:
        self.bar = QFrame(self)
        self.bar.setObjectName("DictationBar")
        self.bar.setFixedHeight(BAR_H)
        self.bar.setCursor(Qt.CursorShape.SizeAllCursor)
        row = QHBoxLayout(self.bar)
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(4)
        self.mic = self._button("DictationMic", "", 32)
        self.mic.clicked.connect(lambda _c=False: self.ctx.bridge.post("toggle", {}))
        self.line = SpokenLine(self.bar, overlay_tokens(self.ctx))
        self.gear = self._button("DictationTool", "语音输入设置", 28)
        self.gear.clicked.connect(lambda _c=False: self.show_panel(self.panel.isHidden()))
        self.cross = self._button("DictationTool", "停止边说边粘贴，按一下开始的录音也会停", 28)
        self.cross.clicked.connect(lambda _c=False: self.closed.emit())
        row.addWidget(self.mic)
        row.addSpacing(6)
        row.addWidget(self.line, 1)
        row.addSpacing(6)
        row.addWidget(self.gear)
        row.addWidget(self.cross)
        self.line.setFixedHeight(BAR_H - 4)
        self.column.addWidget(self.bar)

    def _button(self, name: str, tip: str, size: int) -> QToolButton:
        button = QToolButton(self.bar)
        button.setObjectName(name)
        button.setFixedSize(size, size)
        button.setIconSize(QSize(18, 18))
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if tip:
            button.setToolTip(tr(tip))
            button.setAccessibleName(tr(tip))
        return button

    def _build_panel(self) -> None:
        self.panel = QFrame(self)
        self.panel.setObjectName("DictationCard")
        self.panel_column = column = QVBoxLayout(self.panel)
        column.setContentsMargins(16, 14, 16, 12)
        column.setSpacing(10)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)
        column.addLayout(grid)
        self.form = form = FormBuilder(self.ctx, grid, self.panel)

        def tell(key: str) -> Callable[[object], None]:
            return lambda _v: self.ctx.settings_changed.emit(key)

        form.check("dictation_same_window", "说到一半切了窗口，等切回来再接着贴",
                   on_change=tell("dictation_same_window"))
        form.check("dictation_autostop", "很久没说话就自动停止录音",
                   on_change=tell("dictation_autostop"))
        start = grid.count()
        self.stop_picker = StopPicker(self.ctx, self.panel, typing=False)
        form.add_row("安静多久就停", self.stop_picker)
        self.stop_widgets = form.widgets_since(start)
        form.check("osc_enabled", "发送到 VRChat chatbox（OSC）", on_change=tell("osc_enabled"))
        #: 下拉框要焦点才弹得出来，这里用一排按钮
        self.looks: dict[str, SegmentRow] = {}
        for key, label, labels in (("overlay_size", "悬浮条尺寸", OVERLAY_SIZE_LABELS),
                                   ("overlay_theme", "悬浮条主题", OVERLAY_THEME_LABELS)):
            row = SegmentRow([(value, tr(text)) for value, text in labels.items()], self.panel)
            row.picked.connect(lambda value, key=key: self._pick_look(key, value))
            form.add_row(label, row)
            self.looks[key] = row
        self.hotkey = QLabel(self.panel)        # 录热键要敲键盘，只能在设置页里改
        form.add_row("开关它的热键", self.hotkey)
        self.panel.hide()
        self.column.addWidget(self.panel)
        self.stop_picker.resized.connect(self.place)

    # ---------- 设置面板 ----------
    def _pick_look(self, key: str, value: str) -> None:
        setattr(self.ctx.settings, key, value)
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit(key)

    def sync_panel(self) -> None:
        """设置在别处改了：没有对应的开关和按钮跟着变。"""
        s = self.ctx.settings
        self.form.reload()
        for widget in self.stop_widgets:
            widget.setVisible(s.dictation_autostop)
        self.stop_picker.reload()
        for key, row in self.looks.items():
            row.show_only(getattr(s, key))
        self.hotkey.setText(format_hotkey(s.dictation_hotkey))
        self.place()

    def show_panel(self, on: bool) -> None:
        self.panel.setVisible(on)
        self.place()

    # ---------- 位置 ----------
    def place(self) -> None:
        """小条待在原处；下面放不下设置面板就朝上展开。"""
        panel_h = 0
        if not self.panel.isHidden():
            self.panel_column.activate()
            panel_h = self.panel.sizeHint().height()
        screen = QGuiApplication.screenAt(self.origin) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        up = bool(panel_h) and self.origin.y() + BAR_H + GAP + panel_h > area.bottom()
        self.column.setDirection(QBoxLayout.Direction.BottomToTop if up
                                 else QBoxLayout.Direction.TopToBottom)
        height = BAR_H + (GAP + panel_h if panel_h else 0)
        self.setFixedHeight(height)
        self.move(self.origin.x(), self.origin.y() - (height - BAR_H if up else 0))

    @property
    def dragging(self) -> bool:
        return self._grab is not None

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._grab = event.globalPosition().toPoint() - self.origin

    def mouseMoveEvent(self, event) -> None:
        if self._grab is not None:
            target = event.globalPosition().toPoint() - self._grab
            self.move(self.pos() + target - self.origin)
            self.origin = target

    def mouseReleaseEvent(self, _event) -> None:
        if self._grab is not None:
            self._grab = None
            self.place()                        # 拖到屏幕底下了：面板改朝上
            self.moved.emit(self.origin)

    # ---------- 外观 ----------
    def apply_style(self) -> None:
        """小条跟着悬浮条的主题、尺寸、透明度；展开的设置跟着主界面，里面的开关是照它画的。"""
        s, t, main = self.ctx.settings, overlay_tokens(self.ctx), self.ctx.tokens
        self.tokens = self.line.tokens = t
        self.line.size_name = s.overlay_size
        self.setFixedWidth(bar_width(s.overlay_size))
        self.setWindowOpacity(s.overlay_opacity)
        self.setStyleSheet(
            f"#DictationBar {{ background: {t.surface}; border: 1px solid {t.border};"
            f" border-radius: 14px; }}"
            f"#DictationCard {{ background: {main.surface}; border: 1px solid {main.border};"
            f" border-radius: 14px; }}"
            f"#DictationCard QLabel {{ background: transparent; }}"
            f"#DictationTool {{ border: 0; border-radius: 8px; background: transparent; }}"
            f"#DictationTool:hover {{ background: {t.hover}; }}"
            f"#DictationMic {{ border: 0; border-radius: 16px; background: {t.accent}; }}"
            f"#DictationMic[on=\"true\"] {{ background: {t.danger}; }}")
        ratio = self.devicePixelRatioF()
        self.gear.setIcon(icons.icon("gear", t.dim, 18, ratio=ratio))
        self.cross.setIcon(icons.icon("close", t.dim, 18, ratio=ratio))
        on, self._recording = bool(self._recording), None
        self.set_recording(on)
        self.line.update()

    def set_recording(self, on: bool) -> None:
        if on == self._recording:
            return
        self._recording = on
        self.mic.setProperty("on", on)
        self.mic.style().unpolish(self.mic)
        self.mic.style().polish(self.mic)
        color = "#ffffff" if on else self.tokens.accent_fg
        self.mic.setIcon(icons.icon("mic", color, 18, ratio=self.devicePixelRatioF()))
        tip = tr("停止录音") if on else tr("开始录音")
        self.mic.setToolTip(tip)
        self.mic.setAccessibleName(tip)


class DictationController(QObject):
    """开着「边说边粘贴」和悬浮条时让它出来，把引擎的状态和字送进去。"""

    def __init__(self, ctx: AppContext, parent: QObject | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.clock = clock
        self.window: DictationWindow | None = None
        self._closed = False
        self._started = False                   # 启动时等主窗口画出来再显示
        self._caption = ("", "")
        self._away = False                      # 剩下的字在等切回原来的窗口
        self._was_recording = False
        self._clear_at: float | None = None     # 不在录音时，那行字到点换回提示
        ctx.bridge.state.connect(self._on_state)
        ctx.bridge.engine_event.connect(self._on_event)
        ctx.settings_changed.connect(self._on_setting)
        ctx.scene_applied.connect(self.sync)
        ctx.saved.connect(self.sync)
        ctx.theme_changed.connect(lambda _t: self.sync())
        ctx.rebuild_requested.connect(self._rebuild)

    # ---------- 开关 ----------
    @property
    def wanted(self) -> bool:
        s = self.ctx.settings
        return bool(s.overlay_enabled and s.dictation_paste)

    def start(self) -> None:
        self._started = True
        self.sync()

    def set_paste(self, on: bool) -> None:
        """托盘、`Ctrl+K`、小条上的 ×。"""
        s = self.ctx.settings
        if on == s.dictation_paste:
            return
        s.dictation_paste = on
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("dictation_paste")
        engine = self.ctx.engine
        if not on and engine is not None and engine.unattended:
            self.ctx.bridge.post("toggle", {})  # 按一下开始的录音没人会去停它

    def sync(self) -> None:
        """该不该在、长什么样，都照现在的设置来。"""
        if self._closed or not self._started:
            return
        if not self.wanted:
            self._drop()
        elif self.window is None:
            self._caption, self._clear_at = ("", ""), None
            window = DictationWindow(self.ctx, self._origin())
            window.closed.connect(lambda: self.set_paste(False))
            window.moved.connect(self._remember)
            self.window = window
            window.line.set_text(self._shown(), self._hint())
            window.show()
        else:
            self.window.apply_style()
            if not self.window.dragging:
                self.window.origin = self._origin()
            self.window.sync_panel()

    def _drop(self) -> None:
        window, self.window = self.window, None
        if window is not None:
            window.hide()
            window.deleteLater()

    def _rebuild(self) -> None:
        """换了界面语言。"""
        self._drop()
        self.sync()

    def _origin(self) -> QPoint:
        s = self.ctx.settings
        point = QPoint(s.dictation_x, s.dictation_y)
        width = bar_width(s.overlay_size)
        middle = point + QPoint(width // 2, BAR_H // 2)
        if (point.x(), point.y()) != (-1, -1) and QGuiApplication.screenAt(middle) is not None:
            return point
        area = QGuiApplication.primaryScreen().availableGeometry()
        return QPoint(area.center().x() - width // 2,
                      area.bottom() - BAR_H - int(s.overlay_gap))

    def _remember(self, origin: QPoint) -> None:
        self.ctx.settings.dictation_x = origin.x()
        self.ctx.settings.dictation_y = origin.y()
        self.ctx.schedule_save()

    # ---------- 跟着变 ----------
    def _on_setting(self, key: str) -> None:
        if key in ("dictation_paste", "overlay_enabled"):
            self.sync()
        elif key in SHARED_KEYS and self.window is not None:
            if key in ("overlay_size", "overlay_theme"):
                self.window.apply_style()
            self.window.sync_panel()

    # ---------- 内容 ----------
    def _hint(self) -> str:
        s = self.ctx.settings
        text = (tr("按住 {hk} 说话，或点左边的麦克风") if s.mode == "hold"
                else tr("按 {hk} 或点左边的麦克风开始说话"))
        return text.format(hk=format_hotkey(s.hotkey))

    def _shown(self) -> tuple[str, str]:
        return (tr("切回刚才的窗口，剩下的字会接着粘贴"), "") if self._away else self._caption

    def _on_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name == "dictation_away":            # 小条没出来时也要记着
            self._away = bool(data.get("away"))
        if self.window is None:
            return
        if name == "caption":
            self._caption = (str(data.get("stable") or "").strip(),
                             str(data.get("tentative") or "").strip())
            self._clear_at = None if self._was_recording else self.clock() + OVERLAY_NOTE_S
        elif name in ("overlay_note", "error"):     # 出错也说一声：主窗口多半没开着
            text = str(data.get("text") or data.get("message") or "")
            self._caption = (tr(text), "")
            self._clear_at = self.clock() + OVERLAY_NOTE_S
        elif name != "dictation_away":
            return
        self.window.line.set_text(self._shown(), self.window.line.status)

    def _on_state(self, state: dict) -> None:
        window = self.window
        if window is None:
            return
        phase = state.get("phase")
        recording = phase == PHASE_RECORDING
        if self._was_recording and not recording and self._clear_at is None:
            self._clear_at = self.clock() + OVERLAY_NOTE_S     # 最后一句多留一会儿
        elif recording and not self._was_recording:
            self._caption, self._clear_at = ("", ""), None
        self._was_recording = recording
        if self._clear_at is not None and self.clock() >= self._clear_at:
            self._caption, self._clear_at = ("", ""), None
        loading = bool(self.ctx.models is not None and self.ctx.models.loading)
        busy = recording or loading or phase in (PHASE_FINALIZING, "loading")
        window.line.set_text(self._shown(),
                             phase_status(state, loading)[0] if busy else self._hint())
        window.line.set_bands(state.get("spectrum") if recording else None)
        window.set_recording(recording)

    def close(self) -> None:
        self._closed = True                     # 退出时还会存一次盘，别又冒出来
        self._drop()
