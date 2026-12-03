"""日志：文件（滚动）+ 控制台（有就写，打包成窗口程序时没有也不报错）。

打包成 `--windowed` 的 exe 之后 `sys.stdout` 是 None，直接 `print`/`StreamHandler`
会抛 AttributeError。所以控制台 handler 按存在性决定装不装 —— 从 cmd 启动时
cli.py 会先 attach 父进程控制台，那时它就在。
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

from .paths import logs_dir

_FMT = "%(asctime)s %(levelname)-7s %(name)-12s %(message)s"
_QUIET = ("httpx", "httpcore", "urllib3", "urllib3.connectionpool",
          "onnxruntime", "PIL", "pythonosc")


_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def set_level(level: str) -> None:
    """按设置调整日志级别；写错的值按 INFO。"""
    name = str(level).upper()
    logging.getLogger().setLevel(name if name in _LEVELS else logging.INFO)


def setup_logging(level: str = "INFO", to_file: bool = True) -> Path | None:
    """装好日志，返回日志文件路径（不写文件时返回 None）。幂等。"""
    root = logging.getLogger()
    root.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    for handler in list(root.handlers):
        if getattr(handler, "_lcsay", False):
            root.removeHandler(handler)

    formatter = logging.Formatter(_FMT, datefmt="%H:%M:%S")

    stream = sys.stderr or sys.stdout
    if stream is not None:
        console = logging.StreamHandler(stream)
        console.setFormatter(formatter)
        console._lcsay = True  # type: ignore[attr-defined]
        root.addHandler(console)

    log_path = None
    if to_file:
        log_path = logs_dir() / "lcsay.log"
        file_handler = logging.handlers.RotatingFileHandler(
            log_path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(logging.Formatter(_FMT))
        file_handler._lcsay = True  # type: ignore[attr-defined]
        root.addHandler(file_handler)

    for noisy in _QUIET:
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return log_path
