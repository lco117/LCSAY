"""引擎 → 界面的桥。

Tk 版是「引擎线程往 queue 里塞事件，界面每 80 ms 轮询一次」。Qt 的信号跨线程会自动
排队到接收者所在的线程，所以这里直接把 `on_event` 接成一个信号：没有轮询延迟，
也不会在界面线程之外碰控件。

电平条、状态胶囊这些要连续刷新的东西另走一个约 30 fps 的定时器，读 `Engine.state()`
快照（同 Tk 版 `_tick`，只是更快更顺）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

log = logging.getLogger("ui.bridge")

#: 状态快照的刷新间隔（毫秒）：33 ms ≈ 30 fps，电平条看着是连续的
STATE_INTERVAL_MS = 33


class EngineBridge(QObject):
    """`engine_event(name, payload)`：引擎事件；`state(dict)`：定时快照。

    信号不能叫 `event`：那会盖掉 `QObject.event()`，Qt 的事件分发就断了。
    """

    engine_event = Signal(str, object)
    state = Signal(object)

    def __init__(self, state_provider: Callable[[], dict] | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._state_provider = state_provider
        self._timer = QTimer(self)
        self._timer.setInterval(STATE_INTERVAL_MS)
        self._timer.timeout.connect(self._poll_state)

    # 任意线程都可以调：信号在接收者线程里排队执行
    def post(self, name: str, payload: Any = None) -> None:
        self.engine_event.emit(str(name), payload if payload is not None else {})

    def set_state_provider(self, provider: Callable[[], dict] | None) -> None:
        self._state_provider = provider

    def start(self) -> None:
        if self._state_provider is not None:
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def _poll_state(self) -> None:
        provider = self._state_provider
        if provider is None:
            return
        try:
            snapshot = provider()
        except Exception as exc:                # noqa: BLE001 - 引擎在关闭时可能抛
            log.debug("读取引擎状态失败：%s", exc)
            return
        self.state.emit(snapshot)
