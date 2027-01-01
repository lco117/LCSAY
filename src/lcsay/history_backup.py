"""会话历史库的每日备份，和库坏了之后的恢复。

硬盘掉线、断电、强制关机都可能把 `history.db` 写坏。坏了之后每一句都写不进去，而说话照常，
用户往往很久以后才发现记录没了。所以每天留一份备份；打开时发现库坏了，就把坏的改名留着，
从备份恢复，再把坏库里还读得出来的行补回来。
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .secrets import harden

log = logging.getLogger("history")

BACKUP = "history.backup.db"
#: 自检没通过就留下这个空文件，下次打开时按坏库处理（用着的时候换不了库）
MARK = "history.db.broken"
EVERY_S = 20 * 3600.0
#: SQLite 的错误码：11 = 文件内容坏了，26 = 根本不是数据库文件
_DAMAGED = (11, 26)
TABLES = ("meta", "counters", "sessions", "people", "prints", "events", "lines")


@dataclass(frozen=True)
class Recovery:
    kept: Path                  # 坏掉的库改名放在这里
    backed_up: float            # 用的是哪个时刻的备份；0 = 没有备份
    lines: int                  # 现在库里有多少句


def is_damaged(exc: sqlite3.Error) -> bool:
    """是库坏了，不是正被占用、盘满了这类过一会儿就好的错。"""
    return (getattr(exc, "sqlite_errorcode", 0) & 0xFF) in _DAMAGED


def is_healthy(path: Path) -> bool:
    """整个库自检一遍。读不了是因为坏了才算不健康，别的错照样抛出去。"""
    try:
        with closing(sqlite3.connect(str(path), timeout=10.0)) as db:
            return str(db.execute("PRAGMA quick_check(1)").fetchone()[0]) == "ok"
    except sqlite3.DatabaseError as exc:
        if is_damaged(exc):
            return False
        raise


def back_up(path: Path, now: float | None = None, force: bool = False) -> bool:
    """库没坏、上次备份超过大半天（或 `force`），就备份一份。返回这次有没有备份。"""
    now = time.time() if now is None else now
    target = path.with_name(BACKUP)
    try:
        if not force and 0 <= now - target.stat().st_mtime < EVERY_S:
            return False
    except OSError:
        pass
    part = target.with_name(target.name + ".part")
    try:
        with closing(sqlite3.connect(str(path), timeout=10.0)) as source:
            state = str(source.execute("PRAGMA quick_check(1)").fetchone()[0])
            if state != "ok":
                path.with_name(MARK).touch()
                log.warning("会话历史库自检没通过（%s），下次启动时从备份恢复", state[:200])
                return False
            part.unlink(missing_ok=True)
            # 只写现有的内容；`Connection.backup` 会把删掉的话还占着的空页也抄过去
            source.execute("VACUUM INTO ?", (str(part),))
        with open(part, "r+b") as file:                     # 真写到盘上了，再去换掉旧的那份
            os.fsync(file.fileno())
        harden(part, force=True)
        os.replace(part, target)
        return True
    except (sqlite3.Error, OSError) as exc:
        if isinstance(exc, sqlite3.Error) and is_damaged(exc):
            path.with_name(MARK).touch()
        log.warning("备份会话历史失败：%s", exc)
        return False


def drop_backup(path: Path) -> None:
    """用户删了会话或某个人的声音：备份里也不能还留着。"""
    try:
        path.with_name(BACKUP).unlink(missing_ok=True)
    except OSError as exc:
        log.warning("删除会话历史的备份失败：%s", exc)


def set_aside(path: Path) -> tuple[Path, float]:
    """坏库改名留着，有备份就换上来。返回（坏库现在在哪，备份的时刻）。"""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    kept, n = path.with_name(f"history-damaged-{stamp}.db"), 1
    while any(kept.with_name(kept.name + suffix).exists() for suffix in ("", "-wal", "-shm")):
        n += 1                                              # 同一秒里留过一份了：别盖掉它
        kept = path.with_name(f"history-damaged-{stamp}-{n}.db")
    for suffix in ("", "-wal", "-shm"):                     # 没合进库的最后几句在 -wal 里
        old = path.with_name(path.name + suffix)
        if old.exists():
            os.replace(old, kept.with_name(kept.name + suffix))
    path.with_name(MARK).unlink(missing_ok=True)
    backup = path.with_name(BACKUP)
    try:
        when = backup.stat().st_mtime
        shutil.copyfile(backup, path)
    except OSError:
        when = 0.0
    return kept, when


def salvage(damaged: Path, into: sqlite3.Connection) -> None:
    """把坏库里还读得出来的行补进新库。坏在中间的表从两头各读一遍。"""
    try:
        with closing(sqlite3.connect(str(damaged))) as source:
            source.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()   # 整个都读不了就算了
            for table in TABLES:
                for order in ("ASC", "DESC"):
                    if _copy(source, into, table, order):
                        break
    except sqlite3.Error as exc:
        log.info("坏掉的会话历史库打不开：%s", exc)


def _copy(source: sqlite3.Connection, into: sqlite3.Connection, table: str, order: str) -> bool:
    """整张表都读完了返回 True。"""
    known = [row[1] for row in into.execute(f"PRAGMA table_info({table})")]
    try:
        rows = source.execute(f"SELECT * FROM {table} ORDER BY rowid {order}")
        names = [column[0] for column in rows.description]
        use = [i for i, name in enumerate(names) if name in known]
        sql = (f"INSERT OR REPLACE INTO main.{table}({','.join(names[i] for i in use)}) "
               f"VALUES({','.join('?' * len(use))})")
        for row in rows:
            try:
                into.execute(sql, [row[i] for i in use])
            except sqlite3.IntegrityError:                  # 这一行缺了必须有的内容
                continue
        return True
    except (sqlite3.DatabaseError, UnicodeDecodeError) as exc:
        log.info("坏掉的会话历史库：%s 表没读全（%s）", table, exc)
        return False
