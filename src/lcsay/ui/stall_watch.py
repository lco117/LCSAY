"""把 stallwatch 接到界面：界面线程定时报平安，卡住时留证。"""

from __future__ import annotations

from PySide6.QtCore import QObject, QTimer

from ..paths import logs_dir
from ..stallwatch import StallWatch

BEAT_MS = 1000


class UiStallWatch(QObject):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.watch = StallWatch(logs_dir)
        self._timer = QTimer(self)
        self._timer.setInterval(BEAT_MS)
        self._timer.timeout.connect(self.watch.beat)
        self._timer.start()
        self.watch.start()

    def close(self) -> None:
        self.watch.stop()
        self._timer.stop()
