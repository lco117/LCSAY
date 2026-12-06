"""Qt 画的启动画面：原生启动画面（`lcsay.winsplash`，会动的图标）挂不上时的后备，静止的图标。

只依赖 Qt 和资源路径：它要赶在导入界面模块之前出现。只画图标不写字，写字要先加载
系统字体表，会让它晚出来几百毫秒。不置顶，免得盖住游戏。

不用 QSplashScreen：它显示和收起时会等窗口曝光，等不到就白堵一秒。
"""

from __future__ import annotations

import time

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QLabel

from ..paths import asset_path
from .appicon import app_icon

SIZE = (180, 180)
ICON = 96
#: 最多花这么久等启动画面画上屏
PAINT_WAIT_S = 0.15


def show_splash(app: QApplication) -> QLabel:
    ratio = app.devicePixelRatio()
    pixmap = QPixmap(round(SIZE[0] * ratio), round(SIZE[1] * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#15181d"))
    painter.drawRoundedRect(QRectF(0, 0, *SIZE), 14, 14)
    if asset_path("lcsay.ico").is_file():
        image = app_icon().pixmap(ICON, ICON)
        painter.drawPixmap((SIZE[0] - ICON) // 2, (SIZE[1] - ICON) // 2, ICON, ICON, image)
    painter.end()
    splash = QLabel()
    splash.setWindowFlags(Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint)
    splash.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    splash.setPixmap(pixmap)
    splash.setCursor(Qt.CursorShape.ArrowCursor)
    splash.resize(*SIZE)
    screen = app.primaryScreen()
    if screen is not None:
        splash.move(screen.availableGeometry().center() - splash.rect().center())
    splash.show()
    deadline = time.monotonic() + PAINT_WAIT_S      # 后面要堵住主线程，先让它画出来
    while True:
        app.processEvents()
        handle = splash.windowHandle()
        if (handle is not None and handle.isExposed()) or time.monotonic() > deadline:
            break
    splash.repaint()
    app.processEvents()
    return splash
