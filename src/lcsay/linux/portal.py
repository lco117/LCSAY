"""请桌面截一张图：Wayland 不让程序自己看屏幕，只能走 xdg-desktop-portal。

第一次用时，有的桌面会弹窗问要不要允许；允许之后就不再问（GNOME、KDE 都是这样）。
"""

from __future__ import annotations

import logging
import secrets
from pathlib import Path
from urllib.parse import unquote, urlsplit

import numpy as np
from PySide6.QtCore import SLOT, QEventLoop, QObject, Qt, QTimer, Slot
from PySide6.QtDBus import QDBusConnection, QDBusMessage
from PySide6.QtGui import QImage

log = logging.getLogger("linux.portal")

SERVICE, PATH = "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop"
#: 弹窗问要不要允许时，给用户这么久
WAIT_MS = 60_000


class _Answer(QObject):
    """等桌面的回答：`code` 0 是成功，1 是用户没同意。"""

    def __init__(self, loop: QEventLoop) -> None:
        super().__init__()
        self._loop = loop
        self.code: int | None = None
        self.uri = ""

    @Slot("uint", "QVariantMap")
    def got(self, code: int, results: dict) -> None:
        self.code, self.uri = int(code), str(results.get("uri") or "")
        self._loop.quit()


def _path_of(uri: str) -> Path | None:
    parts = urlsplit(uri)
    return Path(unquote(parts.path)) if parts.scheme == "file" and parts.path else None


def screenshot(wait_ms: int = WAIT_MS) -> np.ndarray | None:
    """整个桌面，（高, 宽, 3）的 BGR。没同意、桌面不支持返回 None。

    等的时候界面照样能动（在这里转一个事件循环），哪个线程都能调。
    """
    bus = QDBusConnection.sessionBus()
    if not bus.isConnected():
        log.warning("截图：连不上 D-Bus")
        return None
    token = f"lcsay_{secrets.token_hex(6)}"
    sender = bus.baseService().removeprefix(":").replace(".", "_")
    request = f"{PATH}/request/{sender}/{token}"
    loop = QEventLoop()
    answer = _Answer(loop)
    # 先订阅再请求：回答可能比「收到了」来得还早
    slot = SLOT("got(uint,QVariantMap)")
    where = (SERVICE, request, "org.freedesktop.portal.Request", "Response")
    if not bus.connect(*where, answer, slot):
        log.warning("截图：收不了桌面的回答")
        return None
    try:
        call = QDBusMessage.createMethodCall(SERVICE, PATH, "org.freedesktop.portal.Screenshot",
                                             "Screenshot")
        call.setArguments(["", {"handle_token": token, "interactive": False}])
        reply = bus.call(call)
        if reply.type() == QDBusMessage.MessageType.ErrorMessage:
            log.warning("截图：桌面不支持（%s：%s）", reply.errorName(), reply.errorMessage())
            return None
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit, Qt.ConnectionType.DirectConnection)
        timer.start(wait_ms)
        if answer.code is None:
            loop.exec()
    finally:
        bus.disconnect(*where, answer, slot)
    path = _path_of(answer.uri) if answer.code == 0 else None
    if path is None:
        log.warning("截图：没有给（%s）", "超时" if answer.code is None else answer.code)
        return None
    return _take(path)


def _take(path: Path) -> np.ndarray | None:
    """读出来就删：这张图是为我们截的，不该留在用户的「图片」文件夹里。"""
    image = QImage(str(path))
    try:
        path.unlink()
    except OSError as exc:
        log.info("截图：临时图片没删掉：%s", exc)
    if image.isNull():
        log.warning("截图：图片读不出来")
        return None
    image = image.convertToFormat(QImage.Format.Format_BGR888)
    rows = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), -1)
    return rows[:, :image.width() * 3].reshape(image.height(), image.width(), 3).copy()
