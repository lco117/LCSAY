"""VRChat 静音联动：游戏里解除静音 = 开始说话，静音 = 结束（效果同按主热键）。

用明确的 `begin()` / `end()` 而不是 `toggle()`：热键和游戏里的开关麦混着用时状态不会反过来。
"""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer, Signal

from ..engine import PHASE_FINALIZING, PHASE_LOADING, PHASE_RECORDING, EngineError
from ..i18n import tr
from .context import AppContext

if TYPE_CHECKING:
    from ..osc_in import MuteListener

log = logging.getLogger("ui.mute")

#: 开关麦点得太快时只认最后一次；引擎正忙时也按这个间隔再看
DEBOUNCE_MS = 200


class MuteSyncController(QObject):
    """`changed()`：监听状态说明（`note`）变了。`start()` 之前不占端口。"""

    changed = Signal()

    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.started = False
        self.listener: MuteListener | None = None
        self.note = ""
        self._want: bool | None = None          # 想要的状态：True 录音中
        self._busy = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(DEBOUNCE_MS)
        self._timer.timeout.connect(self._apply)
        ctx.bridge.engine_event.connect(self._on_event)
        ctx.saved.connect(self.sync)

    def start(self) -> None:
        self.started = True
        self.sync()

    def stop(self) -> None:
        self.started = False
        self._close()

    def _close(self) -> None:
        self._timer.stop()
        self._want = None
        listener, self.listener = self.listener, None
        if listener is not None:
            listener.close()

    def _set_note(self, note: str) -> None:
        if note != self.note:
            self.note = note
            self.changed.emit()

    def sync(self) -> None:
        """按当前设置开 / 关 / 换端口。打开失败时下次保存设置会再试。"""
        if not self.started:
            return
        s = self.ctx.settings
        if s.mode != "mute":
            self._close()
            self._set_note("")
            return
        port = int(s.osc_listen_port)
        if self.listener is not None and self.listener.port == port:
            return
        self._close()
        # 用到才导入：OSC 接收端会带进整个 asyncio，没开联动的人启动时白白多等
        from ..osc_in import MuteListener

        post = self.ctx.bridge.post
        try:
            self.listener = MuteListener(port, lambda muted: post("mute_self", {"muted": muted}))
        except OSError as exc:
            log.warning("静音联动监听端口 %d 失败：%s", port, exc)
            message = tr("静音联动没启动：端口 {port} 打不开（被别的程序占着？）", port=port)
            self._set_note(message)
            self.ctx.flash(message)
            return
        self._set_note(tr("静音联动已开启，正在监听端口 {port}", port=port))

    def _on_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name == "mute_self":
            if self.listener is not None:
                self._want = not data.get("muted")
                self._timer.start()
        elif name == "mute_sync_done":
            self._busy = False
            if self._want is None and data.get("retry") is not None and self.listener is not None:
                self._want = bool(data["retry"])
            if self._want is not None:
                self._timer.start()

    def _apply(self) -> None:
        engine = self.ctx.engine
        if self._want is None or engine is None or self.ctx.closing:
            return
        if self._busy or engine.phase in (PHASE_FINALIZING, PHASE_LOADING):
            self._timer.start()                 # 正在收尾 / 加载：等它完了再办
            return
        want, self._want = self._want, None
        if want == (engine.phase == PHASE_RECORDING):
            return
        self._busy = True
        post = self.ctx.bridge.post

        def work() -> None:
            retry = None
            try:
                result = engine.begin() if want else engine.end()
                if result.get("reason"):        # 刚好撞上收尾
                    retry = want
            except EngineError as exc:
                post("error", {"message": str(exc)})
                post("need_model", {})
            except Exception as exc:
                log.exception("静音联动失败")
                post("error", {"message": f"启动失败：{exc}"})
            finally:
                post("mute_sync_done", {"retry": retry})

        threading.Thread(target=work, name="mute-sync", daemon=True).start()
