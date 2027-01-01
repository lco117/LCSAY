"""VRChat 静音联动：游戏里解除静音 = 开始说话，静音 = 结束（效果同按主热键）。

用明确的 `begin()` / `end()` 而不是 `toggle()`：热键和游戏里的开关麦混着用时状态不会反过来。

接收端口只有这一个：插件要听 OSC 时也由这里打开，收到的每一条转给插件宿主。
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
    from ..oscquery import MutePoller, MuteState, QueryService
    from ..plugins import PluginHost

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
        self.query: QueryService | None = None
        self.poller: MutePoller | None = None
        self._state: MuteState | None = None    # VRChat 的静音状态：推送和主动问共用
        self._key: tuple[bool, int] = (False, 0)    # 现在按哪套设置开着：(自动端口, 固定端口)
        self.note = ""
        self._how = ""                          # 端口是怎么开的 / 为什么没开起来
        self._was_mute = False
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
        self.started = self._was_mute = False
        self._forget()
        self._close()

    def request(self, on: bool) -> None:
        """插件要求开始 / 停止说话：和游戏里开关麦走同一条路（防抖，正忙时等一等）。"""
        if self.started:
            self._want = on
            self._timer.start()

    def _forget(self) -> None:
        self._timer.stop()
        self._want = None

    def _plugins(self) -> PluginHost | None:
        return getattr(self.ctx.engine, "plugins", None)

    def _close(self) -> None:
        poller, self.poller = self.poller, None
        if poller is not None:
            poller.close()
        query, self.query = self.query, None
        if query is not None:
            query.close()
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
        mute = s.mode == "mute"
        if self._was_mute and not mute:
            self._forget()
        elif mute and not self._was_mute:
            self._mute_state().forget()         # 刚选了静音联动：按游戏里现在的状态来
        self._was_mute = mute
        plugins = self._plugins()
        if not mute and not (plugins is not None and plugins.wants_osc()):
            self._close()
            self._set_note("")
            return
        key = (bool(s.osc_query), int(s.osc_listen_port))
        if self.listener is None or self._key != key:
            self._reopen(key)
        self._watch(mute)
        self._set_note(self._how if mute else "")     # 只有插件在听：静音联动那行不用写

    def _watch(self, mute: bool) -> None:
        """静音联动开着时，主动问游戏现在是否静音（软件比游戏晚开时靠这个拿到初始状态）。"""
        if not mute:
            poller, self.poller = self.poller, None
            if poller is not None:
                poller.close()
            return
        if self.poller is None and self.listener is not None:
            from ..oscquery import MutePoller

            self.poller = MutePoller(self._mute_state())

    def _mute_state(self) -> MuteState:
        if self._state is None:
            from ..oscquery import MuteState

            post = self.ctx.bridge.post
            self._state = MuteState(lambda muted: post("mute_self", {"muted": muted}))
        return self._state

    def _fail(self, message: str) -> None:
        self._how = message
        self.ctx.flash(message)

    def _reopen(self, key: tuple[bool, int]) -> None:
        self._close()
        self._key = key
        auto, port = key
        if auto and self._open(0):
            self._advertise()
            return
        if self._open(port):                        # 固定端口；自动方式起不来也退到这里
            self._how = tr("静音联动已开启，正在监听端口 {port}", port=port)
        elif self.ctx.settings.mode == "mute":
            self._fail(tr("静音联动没启动：端口 {port} 打不开（被别的程序占着？）", port=port))
        else:
            self._fail(tr("插件收不到 VRChat 的消息：端口 {port} 打不开（被别的程序占着？）", port=port))  # noqa: E501

    def _open(self, port: int) -> bool:
        # 用到才导入：OSC 接收端会带进整个 asyncio，没开联动的人启动时白白多等
        from ..osc_in import MuteListener

        plugins = self._plugins()
        try:
            self.listener = MuteListener(port, self._mute_state().pushed,
                                         on_message=plugins.osc_message if plugins else None)
        except OSError as exc:
            log.warning("静音联动监听端口 %d 失败：%s", port, exc)
            return False
        return True

    def _advertise(self) -> None:
        from ..oscquery import QueryService

        assert self.listener is not None
        post = self.ctx.bridge.post
        try:
            self.query = QueryService(self.listener.bound_port,
                                      on_fail=lambda why: post("osc_query_failed", {"why": why}))
        except OSError as exc:
            log.warning("OSCQuery 启动失败：%s", exc)
            self._query_failed()
            return
        self._how = tr("静音联动已开启（OSCQuery，自动分配端口）")

    def _query_failed(self) -> None:
        self._fail(tr("OSCQuery 没启动成功，可以关掉「自动分配端口」改用固定端口。"))

    def _on_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name == "mute_self":
            if self.listener is not None and self.ctx.settings.mode == "mute":
                self._want = not data.get("muted")
                self._timer.start()
        elif name == "osc_query_failed":
            if self.query is not None:
                self._query_failed()
                self._set_note(self._how if self.ctx.settings.mode == "mute" else "")
        elif name == "plugin_osc":
            self.sync()
        elif name == "mute_sync_done":
            self._busy = False
            if self._want is None and data.get("retry") is not None and self.started:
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
