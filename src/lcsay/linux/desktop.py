"""和桌面打交道：剪贴板、用默认程序打开东西。"""

from __future__ import annotations

import logging
import subprocess
import threading
from collections.abc import MutableMapping

log = logging.getLogger("linux")

#: 界面线程忙着的时候最多等这么久
CLIPBOARD_WAIT_S = 2.0


def prefer_x11(env: MutableMapping[str, str]) -> None:
    """Wayland 桌面上也走 XWayland：原生 Wayland 不让程序自己定窗口位置、置顶，悬浮条和字幕
    就没法用。没有 X 时 Qt 自己退到 Wayland；用户设过就听用户的。建 QApplication 之前调。"""
    if env.get("DISPLAY") and not env.get("QT_QPA_PLATFORM"):
        env["QT_QPA_PLATFORM"] = "xcb;wayland"


def use_bundled_input_method(env: MutableMapping[str, str]) -> None:
    """PySide6 只带 ibus 的输入法插件，不带 fcitx 的；fcitx5 也认 ibus 那套，改走它才打得了中文。"""
    if env.get("QT_IM_MODULE", "").startswith("fcitx"):
        env["QT_IM_MODULE"] = "ibus"


def set_clipboard(text: str) -> bool:
    """写剪贴板。Qt 的剪贴板只能在界面线程碰，从别的线程来就排队过去、等它写完。"""
    from PySide6.QtCore import QCoreApplication, QThread, QTimer
    from PySide6.QtGui import QGuiApplication

    app = QCoreApplication.instance()
    if not isinstance(app, QGuiApplication):
        return False
    if QThread.currentThread() is app.thread():
        QGuiApplication.clipboard().setText(text)
        return True
    done = threading.Event()
    late = threading.Event()

    def write() -> None:
        if not late.is_set():               # 那边已经当失败处理了，别过后又冒出来
            QGuiApplication.clipboard().setText(text)
            done.set()

    QTimer.singleShot(0, app, write)
    if done.wait(CLIPBOARD_WAIT_S):
        return True
    late.set()
    return done.is_set()


def open_target(target: str) -> bool:
    """用默认程序打开文件、文件夹或网址。"""
    try:
        subprocess.Popen(["xdg-open", target], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return True
    except OSError as exc:
        log.warning("打开 %s 失败：%s", target[:60], exc)
        return False
