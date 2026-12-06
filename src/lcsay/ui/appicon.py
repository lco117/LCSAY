"""应用图标（多尺寸 ico）：窗口、任务栏、启动画面共用。"""

from __future__ import annotations

from PySide6.QtGui import QIcon

from ..paths import asset_path


def app_icon() -> QIcon:
    return QIcon(str(asset_path("lcsay.ico")))
