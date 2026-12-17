"""启动记录条：让「上一次没启动成功」留下痕迹。

1.6.1 一打开就崩，崩在统计和崩溃上报启动之前，官网上一点记录也没有。这里的做法：
启动最开头写一行「正在启动」，主窗口出来后改成「已启动」。下次启动先看这一行，
还是「正在启动」就说明上一次中途挂了（崩溃、被结束进程、断电都算）。

只记版本号和时间，不记路径、不记内容。写不进去（只读目录、磁盘满）不影响启动。
更新脚本也读这个文件：新版本拉起后它在 60 秒内写了「已启动」才算更新成功。
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

log = logging.getLogger(__name__)

STARTING = "starting"
OK = "ok"

#: 本次进程启动时读到的「上一次没启动成功」的记录（没有就是 None）
_previous_failure: dict | None = None
#: 本进程写过「正在启动」才会写「已启动」：冒烟测试（用临时数据目录）不写
_began = False


def marker_path() -> Path:
    from .paths import data_dir

    return data_dir() / "startup.json"


def _read() -> dict:
    try:
        data = json.loads(marker_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(state: str, version: str) -> None:
    try:
        marker_path().write_text(
            json.dumps({"state": state, "version": version, "ts": time.time()}),
            encoding="utf-8")
    except OSError as exc:
        log.debug("写启动记录失败：%s", exc)


def begin(version: str) -> dict | None:
    """进程启动时调用：返回上一次没启动成功的记录（`{"version", "ts"}`），并写下「正在启动」。"""
    global _previous_failure, _began
    _began = True
    old = _read()
    failed = None
    if old.get("state") == STARTING and isinstance(old.get("version"), str):
        failed = {"version": old["version"], "ts": float(old.get("ts") or 0)}
    _previous_failure = failed
    _write(STARTING, version)
    return failed


def mark_ok(version: str) -> None:
    """主窗口已经出来：这一次启动成功了。"""
    if _began:
        _write(OK, version)


def previous_failure() -> dict | None:
    return _previous_failure


def has_started_ok(version: str) -> bool:
    data = _read()
    return data.get("state") == OK and data.get("version") == version
