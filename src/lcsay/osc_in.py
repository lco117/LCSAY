"""接收 VRChat 发出来的 OSC：目前只听自己的静音状态 `MuteSelf`（静音联动用）。

只绑本机回环地址，只在开关打开时占端口（VRChat 默认往 9001 发）。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from pythonosc.dispatcher import Dispatcher
from pythonosc.osc_server import BlockingOSCUDPServer

log = logging.getLogger("osc.in")

MUTE_ADDRESS = "/avatar/parameters/MuteSelf"
LISTEN_HOST = "127.0.0.1"


class _ExclusiveServer(BlockingOSCUDPServer):
    #: 端口被别的程序占着就该报错，不能两边抢着收
    allow_reuse_address = False


class MuteListener:
    """`on_mute(muted)` 在接收线程里回调，只在状态变化时调。打不开端口抛 OSError。"""

    def __init__(self, port: int, on_mute: Callable[[bool], None],
                 host: str = LISTEN_HOST) -> None:
        self.port = int(port)
        self.on_mute = on_mute
        self._last: bool | None = None
        dispatcher = Dispatcher()
        dispatcher.map(MUTE_ADDRESS, self._handle)
        self._server = _ExclusiveServer((host, self.port), dispatcher)
        self.bound_port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        kwargs={"poll_interval": 0.2},
                                        name="osc-in", daemon=True)
        self._thread.start()
        log.info("开始监听 VRChat 静音状态：%s:%d", host, self.bound_port)

    def _handle(self, _address: str, *args: Any) -> None:
        if not args or not isinstance(args[0], (bool, int, float)):
            return
        muted = bool(args[0])
        if muted == self._last:                  # 换模型会重发一遍当前值
            return
        self._last = muted
        try:
            self.on_mute(muted)
        except Exception as exc:                 # noqa: BLE001 - 回调出错不能打死接收线程
            log.info("处理静音状态失败：%s", exc)

    def close(self) -> None:
        try:
            self._server.shutdown()
            self._server.server_close()
        except OSError as exc:
            log.debug("关闭 OSC 监听失败：%s", exc)
        self._thread.join(timeout=2.0)
