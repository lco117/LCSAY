"""模型状态联动的接线：听引擎事件，状态变了就经 OSC 告诉 VRChat。默认关。

状态怎么算见 `lcsay.avatar_state`。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from PySide6.QtCore import QObject, QTimer

from ..avatar_state import IDLE, PARAMETER, AvatarState
from .context import AppContext

log = logging.getLogger("ui.avatar")

TICK_MS = 150
#: 状态没变也隔一阵重发：换模型、进世界后 VRChat 里的参数会归零
RESEND_S = 5.0


class AvatarLinkController(QObject):
    """`start()` 之前、以及开关关着时什么都不发。"""

    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.started = False
        self.state = AvatarState()
        self.clock = time.monotonic
        self._client: Any = None
        self._target: tuple[str, int] = ("", 0)
        self._sent = IDLE
        self._sent_at = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self.tick)
        ctx.bridge.engine_event.connect(self._on_event)
        ctx.bridge.state.connect(self._on_state)
        ctx.saved.connect(self.sync)

    def start(self) -> None:
        self.started = True
        self.sync()

    def play(self, index: int) -> bool:
        """让模型做一个动作；联动没开返回 False。"""
        if not self._timer.isActive():
            return False
        self.state.play(index, self.clock())
        self.tick()
        return True

    def stop(self) -> None:
        self.started = False
        self._close()

    def sync(self) -> None:
        if not (self.started and self.ctx.settings.osc_avatar_state):
            self._close()
        elif not self._timer.isActive():
            self._timer.start()

    def _close(self) -> None:
        if self._timer.isActive():
            self._timer.stop()
            if self._sent != IDLE:          # 关掉时别让模型停在半截状态
                self._send(IDLE)
        self.state.reset()
        self._client = None
        self._sent = IDLE

    def _on_event(self, name: str, payload: object) -> None:
        if self._timer.isActive() and isinstance(payload, dict):
            self.state.event(name, payload, self.clock())
            self.tick()

    def _on_state(self, snapshot: dict) -> None:
        if self._timer.isActive():
            self.state.phase(str(snapshot.get("phase") or ""),
                             str(snapshot.get("mode") or ""), self.clock())

    def tick(self) -> None:
        engine = self.ctx.engine
        tts = getattr(engine, "tts", None)
        self.state.speaking(bool(tts is not None and tts.speaking()))
        now = self.clock()
        current = self.state.current(now)
        if current != self._sent or (current != IDLE and now - self._sent_at >= RESEND_S):
            self._send(current)
            self._sent, self._sent_at = current, now

    def _send(self, value: int) -> None:
        s = self.ctx.settings
        target = (s.osc_host, int(s.osc_port))
        try:
            if self._client is None or target != self._target:
                from pythonosc.udp_client import SimpleUDPClient

                self._client, self._target = SimpleUDPClient(*target), target
            self._client.send_message(PARAMETER, int(value))
        except Exception as exc:            # noqa: BLE001 - 联动发不出去不能影响翻译
            log.debug("模型状态发送失败：%s", exc)
