"""无边框主窗口：自绘标题栏，但保留 Windows 原生的贴边、缩放、阴影与动画。

在 `nativeEvent` 里改系统消息：

- 窗口带 `FramelessWindowHint`（Qt 认为没有边框，几何不会错位），
  再把 `WS_THICKFRAME | WS_CAPTION | WS_MIN/MAXIMIZEBOX` 加回去 ——
  系统据此提供 Aero Snap、Win+方向键、最小化动画和 DWM 阴影；
- `WM_NCCALCSIZE`：客户区 = 整个窗口矩形（吃掉系统标题栏与边框）；
  最大化时系统会把窗口往外扩一圈边框厚度，这里收回来，免得内容被裁掉；
- `WM_NCHITTEST`：窗口边缘返回缩放区，标题栏空白处返回 HTCAPTION
  （拖动、双击最大化、拖到屏幕边贴靠都交给系统）。

非 Windows 平台退化成普通的无边框窗口，标题栏拖动走 `startSystemMove`。
"""

from __future__ import annotations

import ctypes
import logging
import os
import time
from ctypes import wintypes

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPixmap,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from ..i18n import tr
from . import icons
from .theme import Tokens, current_tokens

log = logging.getLogger("ui.window")

IS_WIN = os.name == "nt"

_GWL_STYLE = -16
_WS_THICKFRAME = 0x00040000
_WS_CAPTION = 0x00C00000
_WS_SYSMENU = 0x00080000
_WS_MINIMIZEBOX = 0x00020000
_WS_MAXIMIZEBOX = 0x00010000

_WM_NCCALCSIZE = 0x0083
_WM_NCHITTEST = 0x0084
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20

_HTCLIENT = 1
_HTCAPTION = 2
_HTLEFT, _HTRIGHT, _HTTOP = 10, 11, 12
_HTTOPLEFT, _HTTOPRIGHT, _HTBOTTOM = 13, 14, 15
_HTBOTTOMLEFT, _HTBOTTOMRIGHT = 16, 17

_SM_CXSIZEFRAME, _SM_CYSIZEFRAME, _SM_CXPADDEDBORDER = 32, 33, 92

_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOZORDER, _SWP_FRAMECHANGED = 0x1, 0x2, 0x4, 0x20


class _NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [("rgrc", wintypes.RECT * 3), ("lppos", ctypes.c_void_p)]


class _MARGINS(ctypes.Structure):
    _fields_ = [("left", ctypes.c_int), ("right", ctypes.c_int),
                ("top", ctypes.c_int), ("bottom", ctypes.c_int)]


def _user32():
    if not IS_WIN:
        return None
    try:
        return ctypes.windll.user32
    except Exception:                           # noqa: BLE001
        return None


def _is_zoomed(hwnd: int) -> bool:
    """问系统而不是 `isMaximized()`：双击标题栏是系统自己最大化 / 还原，
    `WM_NCCALCSIZE` 到的时候 Qt 的窗口状态还是旧的。"""
    u = _user32()
    return u is not None and bool(u.IsZoomed(wintypes.HWND(hwnd)))


def _maximized_pad(hwnd: int) -> tuple[int, int]:
    """最大化时系统往屏幕外多扩的边框厚度（物理像素，按窗口所在屏的 DPI）。"""
    u = _user32()
    if u is None:
        return (8, 8)
    try:                                        # pragma: no cover - Windows only
        dpi = u.GetDpiForWindow(wintypes.HWND(hwnd)) or 96
        pad = u.GetSystemMetricsForDpi(_SM_CXPADDEDBORDER, dpi)
        return (u.GetSystemMetricsForDpi(_SM_CXSIZEFRAME, dpi) + pad,
                u.GetSystemMetricsForDpi(_SM_CYSIZEFRAME, dpi) + pad)
    except Exception:                           # noqa: BLE001
        return (8, 8)


class FramelessWindow(QWidget):
    """自绘标题栏的顶层窗口基类。子类调用 `set_caption(title_bar)` 指定可拖动区域。"""

    #: 窗口边缘多宽算「拖这里缩放」（逻辑像素）
    RESIZE_BORDER = 6

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowMinMaxButtonsHint)
        self._caption: QWidget | None = None
        self._native = False
        self.native_ms = 0.0                    # 建系统窗口花了多久，写进启动日志
        if IS_WIN:
            self._native = self._install_native_frame()

    # ---------- Win32 ----------
    def _install_native_frame(self) -> bool:
        u = _user32()
        if u is None:
            return False
        try:                                    # pragma: no cover - Windows only
            started = time.perf_counter()
            hwnd = int(self.winId())            # 第一个系统窗口会带起显卡驱动，可能要半秒以上
            self.native_ms = (time.perf_counter() - started) * 1000
            style = u.GetWindowLongW(hwnd, _GWL_STYLE) & 0xFFFFFFFF
            style |= (_WS_THICKFRAME | _WS_CAPTION | _WS_SYSMENU
                      | _WS_MINIMIZEBOX | _WS_MAXIMIZEBOX)
            u.SetWindowLongW(hwnd, _GWL_STYLE, ctypes.c_long(style - (1 << 32)
                                                             if style >= 1 << 31 else style))
            try:                                # 阴影：把 DWM 边框往客户区里延伸 1 px
                margins = _MARGINS(1, 1, 1, 1)
                ctypes.windll.dwmapi.DwmExtendFrameIntoClientArea(
                    wintypes.HWND(hwnd), ctypes.byref(margins))
            except Exception:                   # noqa: BLE001
                pass
            u.SetWindowPos(wintypes.HWND(hwnd), None, 0, 0, 0, 0,
                           _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_FRAMECHANGED)
            return True
        except Exception as exc:                # noqa: BLE001
            log.warning("原生窗口边框设置失败，退回普通无边框：%s", exc)
            return False

    def nativeEvent(self, event_type, message):
        if not self._native or bytes(event_type) != b"windows_generic_MSG":
            return super().nativeEvent(event_type, message)
        try:                                    # pragma: no cover - Windows only
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == _WM_NCCALCSIZE:
                if msg.wParam and _is_zoomed(int(msg.hWnd or 0)):
                    params = _NCCALCSIZE_PARAMS.from_address(msg.lParam)
                    padx, pady = _maximized_pad(int(msg.hWnd or 0))
                    rc = params.rgrc[0]
                    rc.left += padx
                    rc.top += pady
                    rc.right -= padx
                    rc.bottom -= pady
                return True, 0
            if msg.message == _WM_NCHITTEST:
                return True, self._hit_test()
        except Exception as exc:                # noqa: BLE001
            log.debug("nativeEvent 处理失败：%s", exc)
        return super().nativeEvent(event_type, message)

    def _hit_test(self) -> int:
        pos = self.mapFromGlobal(QCursor.pos())
        x, y, w, h = pos.x(), pos.y(), self.width(), self.height()
        if not self.isMaximized() and not self.isFullScreen():
            b = self.RESIZE_BORDER
            left, right = x < b, x >= w - b
            top, bottom = y < b, y >= h - b
            if top and left:
                return _HTTOPLEFT
            if top and right:
                return _HTTOPRIGHT
            if bottom and left:
                return _HTBOTTOMLEFT
            if bottom and right:
                return _HTBOTTOMRIGHT
            if left:
                return _HTLEFT
            if right:
                return _HTRIGHT
            if top:
                return _HTTOP
            if bottom:
                return _HTBOTTOM
        if self._is_caption_point(pos):
            return _HTCAPTION
        return _HTCLIENT

    def _is_caption_point(self, pos: QPoint) -> bool:
        caption = self._caption
        if caption is None or not caption.isVisible():
            return False
        local = caption.mapFrom(self, pos)
        if not caption.rect().contains(local):
            return False
        child = caption.childAt(local)
        # 按钮自己要接点击；标签、图标、空白都算标题栏
        while child is not None and child is not caption:
            if isinstance(child, QAbstractButton) or child.property("interactive"):
                return False
            child = child.parentWidget()
        return True

    # ---------- 供子类用 ----------
    def set_dark_frame(self, dark: bool) -> None:
        """告诉系统窗框是深色还是浅色。

        拖大窗口时程序还没来得及画的地方由系统先垫上，不说的话它按浅色垫，深色主题下
        右边和底边会闪白。别改成在 WM_ERASEBKGND 里自己刷：整个内容区会跟着闪。
        """
        if not self._native:
            return
        try:                                    # pragma: no cover - Windows only
            value = ctypes.c_int(1 if dark else 0)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(int(self.winId())), _DWMWA_USE_IMMERSIVE_DARK_MODE,
                ctypes.byref(value), ctypes.sizeof(value))
        except Exception as exc:                # noqa: BLE001
            log.debug("设置深色窗框失败：%s", exc)

    def set_caption(self, widget: QWidget) -> None:
        self._caption = widget

    def toggle_maximized(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    # 非 Windows：标题栏拖动退回 Qt 自己的系统移动
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (not self._native and event.button() == Qt.MouseButton.LeftButton
                and self._is_caption_point(event.position().toPoint())):
            handle = self.windowHandle()
            if handle is not None:
                handle.startSystemMove()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if not self._native and self._is_caption_point(event.position().toPoint()):
            self.toggle_maximized()
            return
        super().mouseDoubleClickEvent(event)


class SearchButton(QPushButton):
    """样子像输入框的按钮：左边放大镜和文字，右边一个小框写快捷键。点开设置搜索。"""

    KEYS = "Ctrl+K"

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        t = current_tokens()
        font = self.font()
        font.setPixelSize(11)
        width = QFontMetrics(font).horizontalAdvance(self.KEYS) + 12
        chip = QRectF(self.width() - width - 5.5, (self.height() - 18) / 2 + 0.5, width, 17)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(t.border))
        painter.setBrush(QColor(t.surface))
        painter.drawRoundedRect(chip, 4, 4)
        painter.setPen(QColor(t.dim))
        painter.setFont(font)
        painter.drawText(chip, Qt.AlignmentFlag.AlignCenter, self.KEYS)
        painter.end()


class TitleBar(QWidget):
    """40 px 高的自绘标题栏：侧边栏开合 + 图标 + 标题 + 主题切换 + 最小化/最大化/关闭。"""

    theme_clicked = Signal()
    sidebar_clicked = Signal()
    search_clicked = Signal()

    HEIGHT = 40
    SEARCH_WIDTH = (150, 360)                 # 搜索框最窄、最宽

    def __init__(self, window: FramelessWindow, title: str, icon: QPixmap | None,
                 tokens: Tokens, theme_text: str) -> None:
        super().__init__(window)
        self.setObjectName("TitleBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(self.HEIGHT)
        self._window = window
        self._tokens = tokens

        row = QHBoxLayout(self)
        row.setContentsMargins(14, 0, 0, 0)       # 开合按钮与下面侧边栏的图标对齐
        row.setSpacing(10)
        self._collapsed = False
        self.sidebar_button = QPushButton(self)
        self.sidebar_button.setObjectName("SidebarButton")
        self.sidebar_button.setFixedSize(36, 30)
        self.sidebar_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sidebar_button.setToolTip(tr("收起 / 展开侧边栏"))
        self.sidebar_button.clicked.connect(self.sidebar_clicked)
        row.addWidget(self.sidebar_button)
        self.icon_label = QLabel(self)
        if icon is not None and not icon.isNull():
            ratio = self.devicePixelRatioF()
            scaled = icon.scaled(round(18 * ratio), round(18 * ratio),
                                 Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
            scaled.setDevicePixelRatio(ratio)
            self.icon_label.setPixmap(scaled)
        self.icon_label.setFixedSize(18, 18)
        row.addWidget(self.icon_label)
        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("TitleText")
        row.addWidget(self.title_label)
        row.addStretch(1)

        self.setProperty("desktopOnly", True)  # VR 里不许拖窗口、最小化、关闭
        #: 不进布局：要对着整条标题栏居中，见 `_place_search`
        self.search_button = SearchButton(self)
        self.search_button.setProperty("desktopOnly", False)
        self.search_button.setObjectName("SearchButton")
        self.search_button.setFixedHeight(28)
        self.search_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_button.clicked.connect(self.search_clicked)
        self.theme_button = QPushButton(self)            # 只有图标，现在是什么主题放在提示里
        self.theme_button.setToolTip(theme_text)
        self.theme_button.setAccessibleName(theme_text)
        self.theme_button.setProperty("desktopOnly", False)
        self.theme_button.setObjectName("ThemeButton")
        self.theme_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_button.clicked.connect(self.theme_clicked)
        row.addWidget(self.theme_button)
        row.addSpacing(4)

        self.min_button = self._win_button("min", "WinButton", window.showMinimized)
        self.max_button = self._win_button("max", "WinButton", window.toggle_maximized)
        self.close_button = self._win_button("win_close", "WinClose", window.close)
        for button in (self.min_button, self.max_button, self.close_button):
            row.addWidget(button)
        self.refresh_icons()
        window.installEventFilter(self)

    def _win_button(self, name: str, object_name: str, slot) -> QPushButton:
        button = QPushButton(self)
        button.setObjectName(object_name)
        button.setFixedSize(46, self.HEIGHT)
        button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        button.setProperty("glyph", name)
        button.clicked.connect(slot)
        button.installEventFilter(self)
        return button

    def refresh_icons(self) -> None:
        t = self._tokens
        ratio = self.devicePixelRatioF()
        self.sidebar_button.setIcon(icons.icon("expand" if self._collapsed else "collapse",
                                               t.dim, 18, 1.8, ratio))
        self.sidebar_button.setIconSize(QSize(18, 18))
        self.search_button.setText(f"  {tr('搜索设置')}")
        self.search_button.setIcon(icons.icon("search", t.dim, 14, 2.0, ratio))
        icon_name = "moon" if t.is_dark else "sun"
        self.theme_button.setIcon(icons.icon(icon_name, t.dim, 15, 2.0, ratio))
        maxed = self._window.isMaximized()
        for button in (self.min_button, self.max_button, self.close_button):
            glyph = str(button.property("glyph"))
            if glyph == "max" and maxed:
                glyph = "restore"
            hovered = button.underMouse() and button is self.close_button
            color = "#ffffff" if hovered else t.dim
            button.setIcon(icons.icon(glyph, color, 12, 1.2, ratio))
        self.max_button.setToolTip("")

    def _place_search(self) -> None:
        """在标题栏正中；窗口窄时让开左边的标题和右边的按钮，先缩短，再往旁边挪。"""
        left = self.title_label.geometry().right() + 14
        right = self.theme_button.x() - 12
        low, high = self.SEARCH_WIDTH
        middle = self.width() // 2
        width = max(low, min(high, self.width() * 2 // 5, 2 * min(middle - left, right - middle)))
        width = max(0, min(width, right - left))          # 标题实在太长：宁可更窄，不压到按钮
        x = max(left, min(middle - width // 2, right - width))
        self.search_button.setGeometry(x, (self.HEIGHT - 28) // 2, width, 28)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._place_search()

    def event(self, event: QEvent) -> bool:
        done = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest:      # 标题的字变了
            self._place_search()
        return done

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        state_changed = watched is self._window and kind == QEvent.Type.WindowStateChange
        close_hover = (watched is self.close_button
                       and kind in (QEvent.Type.Enter, QEvent.Type.Leave))
        if state_changed or close_hover:
            self.refresh_icons()
        return False

    def set_sidebar_collapsed(self, collapsed: bool) -> None:
        self._collapsed = bool(collapsed)
        self.refresh_icons()

    def set_theme(self, tokens: Tokens, theme_text: str) -> None:
        self._tokens = tokens
        self.theme_button.setToolTip(theme_text)
        self.theme_button.setAccessibleName(theme_text)
        self.sidebar_button.setToolTip(tr("收起 / 展开侧边栏"))
        self.refresh_icons()
