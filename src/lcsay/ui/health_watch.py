"""把 memguard 接到界面：内存吃紧时暂停可有可无的活并提示；界面卡住时留证。"""

from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, Signal

from ..i18n import tr
from ..memguard import MemoryGuard, StallWatch
from ..paths import logs_dir
from .context import AppContext

BEAT_MS = 1000


class HealthWatch(QObject):
    tight_changed = Signal(bool)

    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.guard = MemoryGuard(self._from_thread)
        self.stall = StallWatch(logs_dir)
        self.tight_changed.connect(self._apply)     # 跨线程用信号，界面的事回到界面线程做
        self._timer = QTimer(self)
        self._timer.setInterval(BEAT_MS)
        self._timer.timeout.connect(self.stall.beat)
        self._timer.start()
        self.guard.start()
        self.stall.start()

    def close(self) -> None:
        self.guard.stop()
        self.stall.stop()
        self._timer.stop()

    def _from_thread(self, tight: bool, _ratio: float, _free: float) -> None:
        self.tight_changed.emit(tight)

    def _apply(self, tight: bool) -> None:
        engine = self.ctx.engine
        if engine is not None:
            engine.memory_tight = tight
            if tight:
                engine.finish_partial("mic")
        if tight:
            self.ctx.flash(tr("电脑内存快用完了：已暂停边说边翻和实时上屏，请关掉不用的程序"))
        else:
            self.ctx.flash(tr("内存缓过来了，边说边翻和实时上屏已恢复"))
