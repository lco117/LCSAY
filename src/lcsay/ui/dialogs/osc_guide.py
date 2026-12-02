"""开启 VRChat OSC 的图文教程：三张实机截图并排，每张下面一句步骤。

文案与图片同 Tk 版 `lcsay/osc_guide.py`（P8 删 Tk 时那份连同重复的常量一起删）。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...paths import asset_path
from .host import OverlayHost

#: (文件名, 序号, 说明)
STEPS: tuple[tuple[str, str, str], ...] = (
    ("1-menu.png", "1", "按 R 打开圆盘，点中间上方的「选项」"),
    ("2-options.png", "2", "在「选项」里点右侧的「OSC」"),
    ("3-osc.png", "3", "点底部开关，等到它变成「已开启」"),
)
SUBTITLE = "VRChat 的 Action Menu 默认按 R 打开；下面三步做完，游戏才会开始接收本程序发出的消息。"
FOOTER_HINT = "开好之后回到「输出」页：勾上「发送到 VRChat chatbox（OSC）」，端口保持 9000。"
#: 向导那一步的正文由这两段拼起来（存 msgid，渲染时才翻译）
BODY_PARTS = (SUBTITLE, FOOTER_HINT)

IMAGE_SIZE = 264


def step_column(parent: QWidget, name: str, number: str, caption: str,
                size: int = IMAGE_SIZE) -> QWidget:
    """一张实机截图 + 序号 + 一句步骤（教程和首次设置向导共用）。"""
    column = QWidget(parent)
    lay = QVBoxLayout(column)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(10)
    picture = QLabel(column)
    picture.setFixedSize(size, size)
    picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
    path = asset_path(f"osc/{name}")
    pixmap = QPixmap(str(path)) if path.is_file() else QPixmap()
    if not pixmap.isNull():
        ratio = column.devicePixelRatioF()
        scaled = pixmap.scaled(round(size * ratio), round(size * ratio),
                               Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        scaled.setDevicePixelRatio(ratio)
        picture.setPixmap(scaled)
    else:                                       # 图丢了也别让整页崩掉，留一块占位
        picture.setText(tr("图片缺失"))
        picture.setProperty("role", "missing")
    lay.addWidget(picture)
    head = QHBoxLayout()
    head.setSpacing(8)
    badge = QLabel(number, column)
    badge.setProperty("role", "badge")
    badge.setFixedSize(22, 22)
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    head.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
    text = QLabel(tr(caption), column)
    text.setWordWrap(True)
    head.addWidget(text, 1)
    lay.addLayout(head)
    lay.addStretch(1)
    return column


def show_osc_guide(host: OverlayHost) -> None:
    def build(card: QFrame, column: QVBoxLayout) -> None:
        title = QLabel(tr("开启 VRChat 的 OSC"), card)
        title.setProperty("role", "h2")
        column.addWidget(title)
        sub = QLabel(tr(SUBTITLE), card)
        sub.setProperty("role", "hint")
        sub.setWordWrap(True)
        column.addWidget(sub)
        grid = QGridLayout()
        grid.setHorizontalSpacing(20)
        grid.setContentsMargins(0, 10, 0, 6)
        for index, (name, number, caption) in enumerate(STEPS):
            grid.addWidget(step_column(card, name, number, caption), 0, index)
        column.addLayout(grid)
        footer = QHBoxLayout()
        hint = QLabel(tr(FOOTER_HINT), card)
        hint.setProperty("role", "hint")
        hint.setWordWrap(True)
        footer.addWidget(hint, 1)
        close = QPushButton(tr("关闭"), card)
        close.setProperty("kind", "primary")
        close.clicked.connect(lambda: host.close_card())
        footer.addWidget(close)
        column.addLayout(footer)

    host.show_card(build, width=900, escape=host.close_card, enter=host.close_card)
