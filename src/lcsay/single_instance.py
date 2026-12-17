"""单实例：同一个数据目录只跑一个 LCSAY。

用户点了 × 以为退出了（其实收进了托盘），再双击图标就会多开一个。这里的做法：
启动时先试着连「第一个实例」开的本地管道，连上了就让它把主窗口叫到前面，自己直接退出。
数据目录不同的（比如开发时设了 LCSAY_HOME）互不影响。
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Callable

from PySide6.QtCore import QObject
from PySide6.QtNetwork import QLocalServer, QLocalSocket

log = logging.getLogger(__name__)

_CONNECT_MS = 500
_WRITE_MS = 500
_MESSAGE = b"show\n"


def _pipe_name() -> str:
    from .paths import data_root

    try:
        root = str(data_root().resolve())
    except OSError:
        root = str(data_root())
    digest = hashlib.sha1(root.lower().encode("utf-8")).hexdigest()[:12]
    return f"lcsay-instance-{digest}"


def _allow_foreground() -> None:
    """让被唤醒的那个实例有资格抢到前台（否则 Windows 只会让任务栏图标闪一下）。"""
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.user32.AllowSetForegroundWindow(-1)     # ASFW_ANY
    except Exception:                                         # noqa: BLE001
        pass


def notify_running() -> bool:
    """已有实例在跑 → 通知它把窗口叫出来并返回 True；没有就返回 False。"""
    sock = QLocalSocket()
    sock.connectToServer(_pipe_name())
    if not sock.waitForConnected(_CONNECT_MS):
        return False
    _allow_foreground()
    sock.write(_MESSAGE)
    sock.flush()
    sock.waitForBytesWritten(_WRITE_MS)
    sock.disconnectFromServer()
    return True


class InstanceServer(QObject):
    """第一个实例开着的管道。别的进程连上来就等于说「把窗口叫出来」。"""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._on_connection)
        self._on_show: Callable[[], None] | None = None
        self._pending = False                   # 界面还没建好时被叫了一次，建好后补上
        self._socks: list[QLocalSocket] = []

    def listen(self) -> bool:
        name = _pipe_name()
        QLocalServer.removeServer(name)         # 上次崩溃留下的残骸（Windows 上无害）
        ok = self._server.listen(name)
        if not ok:
            log.warning("单实例管道开不起来：%s", self._server.errorString())
        return ok

    def set_handler(self, on_show: Callable[[], None]) -> None:
        self._on_show = on_show
        if self._pending:
            self._pending = False
            on_show()

    def close(self) -> None:
        """退出前关掉：重启时新进程马上就要来占这个名字。"""
        self._server.close()

    def _on_connection(self) -> None:
        while (sock := self._server.nextPendingConnection()) is not None:
            self._socks.append(sock)
            sock.readyRead.connect(lambda s=sock: self._on_ready(s))
            sock.disconnected.connect(lambda s=sock: self._drop(s))
            if sock.bytesAvailable():
                self._on_ready(sock)

    def _on_ready(self, sock: QLocalSocket) -> None:
        sock.readAll()
        if self._on_show is None:
            self._pending = True
            return
        try:
            self._on_show()
        except Exception:
            log.exception("叫出主窗口失败")

    def _drop(self, sock: QLocalSocket) -> None:
        if sock in self._socks:
            self._socks.remove(sock)
        try:
            sock.deleteLater()
        except RuntimeError:                    # 退出时 Qt 已先一步销毁了它
            pass
