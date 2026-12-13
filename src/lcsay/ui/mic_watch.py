"""盯着 VRChat 选的是哪个麦克风：和现在的设置对不上就报出来（右下角和「同声传译」页）。

开不开同声传译都看 —— VRChat 一直选着虚拟声卡、这边却没往里送声音，对方就什么都听不到。
只读 VRChat 自己写的日志。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, Signal

from ..i18n import tr
from ..tts_route import mic_problem
from ..vrchat_log import MicTail
from .context import AppContext

WATCH_MS = 2000


def mic_text(kind: str, name: str) -> tuple[str, str]:
    """（右下角那一行, 完整说明）；没问题时两个都是空串。"""
    if kind == "unheard":
        return (tr("VRChat 麦克风不对，别人听不到朗读"),
                tr("VRChat 现在用的麦克风是「{name}」，对方听不到朗读。请在 VRChat 里改成 CABLE Output（VR 和桌面模式的麦克风是分开设置的）。", name=name))  # noqa: E501
    if kind == "silent":
        return (tr("VRChat 麦克风是 CABLE Output，别人可能听不到你"),
                tr("VRChat 现在用的麦克风是「{name}」，但本软件现在没有往里面送你的声音，对方可能听不到你。请在「同声传译」页让「我的麦克风原声」由本软件送并打开「同声传译关着时也送」，或在 VRChat 里换回真麦克风。", name=name))  # noqa: E501
    return "", ""


class MicWatch(QObject):
    changed = Signal()

    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.tail = MicTail()
        self.name = ""                  # VRChat 现在用的麦克风；没在跑就是空串
        self.kind = ""                  # 见 tts_route.mic_problem
        self._timer = QTimer(self)
        self._timer.setInterval(WATCH_MS)
        self._timer.timeout.connect(self.check)
        self._timer.start()
        ctx.saved.connect(self.check)

    def check(self) -> None:
        name = self.tail.current()
        kind = mic_problem(self.ctx.settings, name)
        if (name, kind) != (self.name, self.kind):
            self.name, self.kind = name, kind
            self.changed.emit()
