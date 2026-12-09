"""同声传译的开启步骤：装虚拟声卡、打开开关、在 VRChat 里选麦克风。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ..widgets.cable_button import CableInstallButton, cable_credit
from ..widgets.voice_flow import DESIGN_H, DESIGN_W, VoiceFlowDiagram
from .host import OverlayHost

SUBTITLE = "译文要经过一块虚拟声卡，才能被 VRChat 当成麦克风听到。没有调音软件的话，按下面做一遍。"
STEPS: tuple[str, ...] = (
    "点右边的「一键安装 VB-CABLE」，允许管理员授权，在弹出的安装程序里点「Install Driver」，装完重启电脑。",  # noqa: E501
    "回到「同声传译」页打开开关，状态显示「正在输出到 CABLE Input」就接上了。",
    "在 VRChat 的设置里把麦克风选成「CABLE Output」。你的真麦克风和译文都从这一路过去。",
    "朗读时需要保持开麦：把「语音识别」页的触发方式改成按键开关或按住说话。",
    "点「测试」，确认识别用的麦克风听不到朗读（否则会自己认自己）。",
)
FOOTER = "用 Voicemeeter、ASIO Link 等自己混音的话不用装：在「高级选项」里把「朗读输出到」选成空闲的虚拟播放设备，并关掉「把我的麦克风一起送进去」。走 VB-CABLE 时，本软件关掉后对方就听不到你了。"  # noqa: E501
WIDTH = 680
SIDE = 26                                   # 浮层卡片左右边距（host.show_card 里定的）
BAR = 16                                    # 给滚动条留的宽度


def show_tts_guide(host: OverlayHost, flash: Callable[[str], None] = lambda _text: None) -> None:
    def build(card: QFrame, column: QVBoxLayout) -> None:
        title = QLabel(tr("开启同声传译"), card)
        title.setProperty("role", "h2")
        column.addWidget(title)

        # 图 + 五步放在能滚动的区域里：最小窗口也看得全，不会把按钮挤出去
        body = QWidget(card)
        body.setObjectName("guideBody")
        body.setStyleSheet("#guideBody { background: transparent; }")
        inner = QVBoxLayout(body)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(10)
        sub = QLabel(tr(SUBTITLE), body)
        sub.setProperty("role", "hint")
        sub.setWordWrap(True)
        inner.addWidget(sub)
        diagram = VoiceFlowDiagram(body)
        diagram.setFixedHeight(round((WIDTH - 2 * SIDE - BAR) * DESIGN_H / DESIGN_W))
        inner.addWidget(diagram)
        inner.addSpacing(4)
        for number, step in enumerate(STEPS, 1):
            row = QHBoxLayout()
            row.setSpacing(10)
            badge = QLabel(str(number), body)
            badge.setProperty("role", "badge")
            badge.setFixedSize(22, 22)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
            text = QLabel(tr(step), body)
            text.setWordWrap(True)
            row.addWidget(text, 1)
            if number == 1:
                install = CableInstallButton(flash, body)
                row.addWidget(install, 0, Qt.AlignmentFlag.AlignTop)
            inner.addLayout(row)
            if number == 1:
                inner.addWidget(cable_credit(body))
        inner.addSpacing(4)
        hint = QLabel(tr(FOOTER), body)
        hint.setProperty("role", "hint")
        hint.setWordWrap(True)
        inner.addWidget(hint)

        width = WIDTH - 2 * SIDE
        body.setFixedWidth(width - BAR)
        wanted = inner.totalHeightForWidth(width - BAR)
        if wanted <= 0:
            wanted = body.sizeHint().height()
        room = max(240, host.height() - 60 - 130)      # 减去浮层边距、标题和底下的按钮行
        scroll = QScrollArea(card)
        scroll.setWidgetResizable(False)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")
        scroll.viewport().setAutoFillBackground(False)
        scroll.setWidget(body)
        body.setFixedHeight(wanted)
        scroll.setFixedHeight(min(wanted, room))
        column.addWidget(scroll)

        footer = QHBoxLayout()
        footer.addStretch(1)
        close = QPushButton(tr("关闭"), card)
        close.setProperty("kind", "primary")
        close.clicked.connect(lambda: host.close_card())
        footer.addWidget(close)
        column.addLayout(footer)

    host.show_card(build, width=WIDTH, escape=host.close_card, enter=host.close_card)
