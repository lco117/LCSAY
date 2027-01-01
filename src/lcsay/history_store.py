"""会话历史与声纹库的落盘层：一个 SQLite 文件 + 两个音频目录。

- 一次启动 = 一个会话；第一句话出现时才建，空会话不留痕。
- `audio/<会话>/<句号>.*`：每句的录音，格式可选（见 `recordings`）。
  受保留天数与容量上限清理（收藏的会话除外）。
- `voices/<声纹号>.wav`：声纹的试听片段，只跟着声纹走，不受录音清理影响。
- 清理只删录音，文字记录留着；要删文字得整场删除。

所有方法线程安全：写库的线程写、界面线程读。写和读各用一个连接：硬盘忙的时候一次提交
能卡几十秒，读的人（界面、实时认人）不用跟着等。
"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import threading
import time
import wave
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from . import history_backup, recordings
from .paths import data_dir
from .secrets import harden

log = logging.getLogger("history")

RATE = 16000
DAY_S = 86400.0
#: 一条 SQL 里最多带几个占位符（老版本 SQLite 上限 999）
_BATCH = 900
#: 有人正在写时，卡片汇总最多等这么久去看哪几场动过；等不到就当场重算
TOUCH_WAIT_S = 0.2

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
    id TEXT PRIMARY KEY, started REAL NOT NULL, ended REAL NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0, title TEXT NOT NULL DEFAULT '',
    number INTEGER NOT NULL DEFAULT 0, uid TEXT NOT NULL DEFAULT '',
    world TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '',
    opened REAL NOT NULL DEFAULT 0, closed REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS counters(name TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS lines(
    id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL, ts REAL NOT NULL,
    channel TEXT NOT NULL, src TEXT NOT NULL, dst TEXT NOT NULL DEFAULT '',
    seconds REAL NOT NULL DEFAULT 0, audio TEXT NOT NULL DEFAULT '',
    audio_bytes INTEGER NOT NULL DEFAULT 0, person INTEGER, how TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '', score REAL, vec BLOB, parts TEXT NOT NULL DEFAULT '',
    star INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
    hot INTEGER NOT NULL DEFAULT 0, hotword TEXT NOT NULL DEFAULT '',
    hotorig TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS lines_session ON lines(session, id);
CREATE INDEX IF NOT EXISTS lines_time ON lines(session, ts, id);
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL, ts REAL NOT NULL,
    kind TEXT NOT NULL, name TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0,
    members TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS events_session ON events(session, ts);
CREATE INDEX IF NOT EXISTS lines_person ON lines(person);
CREATE TABLE IF NOT EXISTS people(
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL DEFAULT '',
    number INTEGER NOT NULL DEFAULT 0, library INTEGER NOT NULL DEFAULT 0,
    session TEXT NOT NULL DEFAULT '', created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS prints(
    id INTEGER PRIMARY KEY AUTOINCREMENT, person INTEGER NOT NULL, vec BLOB NOT NULL,
    source TEXT NOT NULL DEFAULT 'auto', session TEXT NOT NULL DEFAULT '', line INTEGER,
    start INTEGER NOT NULL DEFAULT 0, stop INTEGER NOT NULL DEFAULT 0,
    seconds REAL NOT NULL DEFAULT 0, audio TEXT NOT NULL DEFAULT '', created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS prints_person ON prints(person);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
"""

LINE_FIELDS = ("person", "how", "status", "score", "vec", "parts", "seconds", "star", "note",
               "hot", "hotword", "hotorig", "src", "dst")


@dataclass
class Squeezed:
    """压缩旧录音的结果。"""

    done: int = 0
    kept: int = 0                    # 读不了、核对不上或压不小，原样留着
    freed: int = 0                   # 省下多少字节
    cancelled: bool = False


def history_dir() -> Path:
    return data_dir() / "history"


def write_wav(path: Path, pcm: np.ndarray) -> int:
    """16 kHz 单声道 16-bit。返回文件字节数。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (np.clip(pcm, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(data)
    return path.stat().st_size


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wav:
        frames = wav.readframes(wav.getnframes())
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def _moment(value: Any) -> float:
    """导入包里的时刻：得是界面能画出来的时间（Infinity、1e18 会让 localtime 抛错）。"""
    ts = float(value)
    if not 0 <= ts < 2**32:                      # NaN 两边都不成立
        raise ValueError(f"时间不对：{value!r}")
    return ts


def pack_vec(vec: np.ndarray | None) -> bytes | None:
    return None if vec is None else np.asarray(vec, dtype=np.float32).tobytes()


def unpack_vec(blob: bytes | None) -> np.ndarray | None:
    return None if not blob else np.frombuffer(blob, dtype=np.float32)


def _batches(values: Sequence[Any]) -> Iterator[tuple[str, list[Any]]]:
    """把 `IN (...)` 的参数切成一批批：`(占位符, 这一批的值)`。"""
    for start in range(0, len(values), _BATCH):
        part = list(values[start:start + _BATCH])
        yield ",".join("?" * len(part)), part


def _segments(visits: Sequence[dict], times: Sequence[float], ended: float) -> list[dict]:
    """进房记录（按时间排好）+ 本场各句时刻 → 依次待过的世界。"""
    out = []
    for index, visit in enumerate(visits):
        start = visit["ts"]
        following = visits[index + 1]["ts"] if index + 1 < len(visits) else None
        lines = sum(1 for t in times
                    if (index == 0 or t >= start) and (following is None or t < following))
        out.append({"id": visit["id"], "world": visit["name"], "start": start,
                    "end": following if following is not None else max(ended, start),
                    "lines": lines, "people": visit["count"]})
    return out


def rosters(events: Sequence[dict]) -> dict[int, dict]:
    """按进房记录分段数人：`{进房事件号: {"here": …, "joined": …, "left": …}}`。

    三项依次是进来时就在的、后来加入的、走了的。

    事件要按时间排好。三个都是空列表就是没记下名单。扫一遍就够，长会话实时刷新用得上。
    """
    out: dict[int, tuple[list[str], dict, dict]] = {}
    current: tuple[list[str], dict, dict] | None = None
    for event in events:
        if event["kind"] == "world":
            here: list[str] = []
            if event["members"]:
                try:
                    here = [str(n) for n in json.loads(event["members"])]
                except (ValueError, TypeError):
                    here = []
            current = out[event["id"]] = (here, {}, {})
        elif current is None:
            continue
        elif event["kind"] == "join":
            if event["name"] not in current[0]:
                current[1][event["name"]] = None
            current[2].pop(event["name"], None)
        elif event["kind"] == "leave":
            current[2][event["name"]] = None
    return {visit: {"here": here, "joined": list(joined), "left": list(gone)}
            for visit, (here, joined, gone) in out.items()}


#: 卡片汇总（谁说了多少、时间轴、猜语言的样句）按会话缓存；这些触发器记下哪场要重算。
#: 建在连接自己的临时库里，不进用户的历史文件；不管从哪条路写进来的都逃不掉。
_TOUCH = """
CREATE TEMP TABLE IF NOT EXISTS touched(session TEXT PRIMARY KEY);
CREATE TEMP TRIGGER IF NOT EXISTS touch_add AFTER INSERT ON main.lines
BEGIN INSERT OR IGNORE INTO touched VALUES(new.session); END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_drop AFTER DELETE ON main.lines
BEGIN INSERT OR IGNORE INTO touched VALUES(old.session); END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_edit
AFTER UPDATE OF session, ts, channel, src, seconds, person, parts ON main.lines
BEGIN INSERT OR IGNORE INTO touched VALUES(old.session), (new.session); END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_who_add AFTER INSERT ON main.people
WHEN new.number>0 BEGIN INSERT OR IGNORE INTO touched VALUES('*'); END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_who_drop AFTER DELETE ON main.people
WHEN old.number>0 BEGIN INSERT OR IGNORE INTO touched VALUES('*'); END;
CREATE TEMP TRIGGER IF NOT EXISTS touch_who_edit AFTER UPDATE OF name, number ON main.people
BEGIN INSERT OR IGNORE INTO touched VALUES('*'); END;
"""


class _WriteLock:
    """写库的锁（可重入）：知道是不是我这个线程拿着；最外层放开之前调一次 `leaving`。"""

    def __init__(self, leaving: Callable[[], None]) -> None:
        self._lock, self._leaving = threading.RLock(), leaving
        self._owner, self._depth = 0, 0

    def mine(self) -> bool:
        return self._owner == threading.get_ident()

    def acquire(self, timeout: float = -1) -> bool:
        if not self._lock.acquire(timeout=timeout):
            return False
        self._owner = threading.get_ident()
        self._depth += 1
        return True

    def release(self) -> None:
        self._depth -= 1
        try:
            if not self._depth:
                self._owner = 0
                self._leaving()
        finally:
            self._lock.release()

    def __enter__(self) -> None:
        self.acquire()

    def __exit__(self, *_exc: object) -> None:
        self.release()


class HistoryStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else history_dir()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "history.db"
        self._lock = _WriteLock(self._count_changes)
        self._reader: sqlite3.Connection | None = None      # 只读的连接；None = 和写共用一个
        self._read_lock = threading.RLock()
        self._details: dict[str, dict] = {}     # 会话 → shares / voices / sample
        self._own_changes = 0                   # 清 touched 记号也算进 total_changes，要减掉
        self._revision = 0
        self._last_line = 0                     # 发出去的最后一个句号
        self._line_lock = threading.Lock()
        #: 这次打开时发现库坏了、换成了备份：说明换了什么（界面拿它提示一次）
        self.recovery: history_backup.Recovery | None = None
        with self._lock:
            damaged = self.path.with_name(history_backup.MARK).exists()
            if not damaged:
                try:
                    self._open()
                except sqlite3.DatabaseError as exc:
                    if not history_backup.is_damaged(exc):
                        raise
                    self._db.close()
                    log.warning("会话历史库坏了（%s），从备份恢复", exc)
                    damaged = True
            if damaged:
                self._recover()
            self._open_reader()
            self._last_line = self._newest_line()
        harden(self.path)                      # 里面是说过的话和声纹：只给本人读
        # -wal / -shm 是同一份内容的一部分。收权限要起子进程，第一句话正等着建库：放后台
        threading.Thread(target=self._harden_log, name="history-acl", daemon=True).start()

    def _open(self) -> None:
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10.0)
        self._db.row_factory = sqlite3.Row
        self._tune()
        with self._db:
            self._db.executescript(SCHEMA)
            self._migrate()
        self._db.executescript(_TOUCH)

    def _open_reader(self) -> None:
        if str(self._db.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
            return                              # 没有 WAL（网络盘）：两个连接会互相挡
        reader = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10.0)
        reader.row_factory = sqlite3.Row
        reader.execute("PRAGMA query_only=ON")
        self._reader = reader

    def _recover(self) -> None:
        """坏库改名留着，换上备份（没有就新建），再补回坏库里读得出来的。"""
        kept, when = history_backup.set_aside(self.path)
        sources = [kept]
        if when and not history_backup.is_healthy(self.path):
            log.warning("会话历史的备份也坏了，新建一个库")
            history_backup.drop_backup(self.path)       # 换上来的就是它的副本，下面改名留着
            copy, when = history_backup.set_aside(self.path)
            sources.insert(0, copy)                     # 先补旧的，再拿原来那个库盖上去
        self._open()
        with self._db:
            for source in sources:
                history_backup.salvage(source, self._db)
        lines = int(self._db.execute("SELECT COUNT(*) FROM lines").fetchone()[0])
        self.recovery = history_backup.Recovery(kept, when, lines)
        log.warning("会话历史已恢复：%d 句；坏掉的库留在 %s", lines, kept)

    def back_up(self, force: bool = False) -> None:
        """每天备份一次。另开一个连接去读，不挡住正在写的。"""
        history_backup.back_up(self.path, force=force)

    def drop_backup(self) -> None:
        history_backup.drop_backup(self.path)

    def _harden_log(self) -> None:
        for suffix in ("-wal", "-shm"):
            harden(self.path.with_name(self.path.name + suffix))

    def _tune(self) -> None:
        """WAL：每记一句不用再反复刷盘（识别线程上写的，慢了会拖出字），读写也不互相挡。

        `synchronous=NORMAL` 在 WAL 下断电最多丢最后几句，库不会坏。放在网络盘等
        不支持 WAL 的地方时 SQLite 保持原来的日志方式，照常能用。
        """
        try:
            mode = self._db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() == "wal":
                self._db.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.OperationalError as exc:        # 另一个实例正占着：下次打开再切
            log.info("历史库没能切到 WAL：%s", exc)

    def _migrate(self) -> None:
        """旧库补上后来加的列；没编号的会话按开始时间补号。"""
        have = {row["name"] for row in self._db.execute("PRAGMA table_info(sessions)")}
        if "title" not in have:
            self._db.execute("ALTER TABLE sessions ADD COLUMN title TEXT NOT NULL DEFAULT ''")
        if "number" not in have:
            self._db.execute("ALTER TABLE sessions ADD COLUMN number INTEGER NOT NULL DEFAULT 0")
        if "uid" not in have:
            self._db.execute("ALTER TABLE sessions ADD COLUMN uid TEXT NOT NULL DEFAULT ''")
        if "world" not in have:
            self._db.execute("ALTER TABLE sessions ADD COLUMN world TEXT NOT NULL DEFAULT ''")
        if "summary" not in have:         # 「总结这场会话」的结果，跟着会话一起删
            self._db.execute("ALTER TABLE sessions ADD COLUMN summary TEXT NOT NULL DEFAULT ''")
        for name in ("opened", "closed"):   # 那次软件是什么时候打开、退出的；0 = 不知道
            if name not in have:
                self._db.execute(f"ALTER TABLE sessions ADD COLUMN {name} REAL NOT NULL DEFAULT 0")
        marks = {row["name"] for row in self._db.execute("PRAGMA table_info(lines)")}
        if "star" not in marks:
            self._db.execute("ALTER TABLE lines ADD COLUMN star INTEGER NOT NULL DEFAULT 0")
        if "note" not in marks:
            self._db.execute("ALTER TABLE lines ADD COLUMN note TEXT NOT NULL DEFAULT ''")
        if "hot" not in marks:            # 热词标记：1 确认是口述，-1 不是我说的
            self._db.execute("ALTER TABLE lines ADD COLUMN hot INTEGER NOT NULL DEFAULT 0")
        if "hotword" not in marks:
            self._db.execute("ALTER TABLE lines ADD COLUMN hotword TEXT NOT NULL DEFAULT ''")
        if "hotorig" not in marks:        # 补救前的原文和译文（JSON），撤销与导出用
            self._db.execute("ALTER TABLE lines ADD COLUMN hotorig TEXT NOT NULL DEFAULT ''")
        folks = {row["name"] for row in self._db.execute("PRAGMA table_info(people)")}
        if "vrc" not in folks:            # 绑定的 VRChat 名字：不在场的时候不会被认成他
            self._db.execute("ALTER TABLE people ADD COLUMN vrc TEXT NOT NULL DEFAULT ''")
        columns = {row["name"] for row in self._db.execute("PRAGMA table_info(events)")}
        if "members" not in columns:
            self._db.execute("ALTER TABLE events ADD COLUMN members TEXT NOT NULL DEFAULT ''")
        for row in self._db.execute(
                "SELECT id FROM sessions WHERE number=0 ORDER BY started, id").fetchall():
            self._db.execute("UPDATE sessions SET number=? WHERE id=?",
                             (self._next_number(), row["id"]))

    def _next_number(self) -> int:
        """会话编号只增不减：删掉的号不再发给别人。调用方已经在事务里。"""
        row = self._db.execute("SELECT value FROM counters WHERE name='session'").fetchone()
        top = self._db.execute("SELECT COALESCE(MAX(number),0) AS n FROM sessions").fetchone()
        value = max(row["value"] if row else 0, top["n"]) + 1
        self._db.execute("INSERT OR REPLACE INTO counters(name, value) VALUES('session', ?)",
                         (value,))
        return value

    def close(self) -> None:
        with self._lock, self._read_lock:
            if self._reader is not None:
                self._reader.close()
            self._db.close()

    # ---------- 底层 ----------
    @contextmanager
    def _reading(self) -> Iterator[sqlite3.Connection]:
        """读库用的连接：别的线程正在写也不用等它。

        自己这个线程正写到一半时用写的那个，才看得见还没提交的。
        """
        if self._reader is None or self._lock.mine():
            with self._lock:
                yield self._db
        else:
            with self._read_lock:
                yield self._reader

    def _rows(self, sql: str, args: Sequence[Any] = ()) -> list[dict]:
        with self._reading() as db:
            return [dict(row) for row in db.execute(sql, tuple(args)).fetchall()]

    def _one(self, sql: str, args: Sequence[Any] = ()) -> dict | None:
        rows = self._rows(sql, args)
        return rows[0] if rows else None

    def _run(self, sql: str, args: Sequence[Any] = ()) -> int:
        with self._lock, self._db:
            cursor = self._db.execute(sql, tuple(args))
            return int(cursor.lastrowid or 0)

    @property
    def revision(self) -> int:
        """库里的东西每改一次就变：界面拿它判断要不要重画。"""
        return self._revision

    def _count_changes(self) -> None:
        """写完（已经提交）放开锁之前记下版本：先变版本后提交的话，界面会拿旧内容当新的。"""
        with suppress(sqlite3.ProgrammingError, AttributeError):    # 关掉了、还没打开
            self._revision = self._db.total_changes - self._own_changes

    def file(self, relative: str) -> Path:
        return self.root / relative

    def audio_file(self, relative: str) -> Path:
        """录音现在在哪。库从备份恢复过的话，记的可能还是压缩之前的文件名。"""
        path = self.file(relative)
        if not path.is_file():
            for suffix in recordings.SUFFIXES:
                other = path.with_suffix(suffix)
                if other.is_file():
                    return other
        return path

    def _remove_file(self, relative: str) -> None:
        if not relative:
            return
        try:
            self.audio_file(relative).unlink()
        except OSError:
            pass

    # ---------- 会话 ----------
    def new_session(self, started: float | None = None) -> str:
        now = time.time() if started is None else float(started)
        base = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        with self._lock:
            sid, n = base, 1
            while self._one("SELECT id FROM sessions WHERE id=?", (sid,)):
                n += 1
                sid = f"{base}-{n}"
            with self._db:
                self._db.execute(
                    "INSERT INTO sessions(id, started, ended, number) VALUES(?,?,?,?)",
                    (sid, now, now, self._next_number()))
        return sid

    def set_span(self, sid: str, opened: float, closed: float = 0.0) -> None:
        """记下这一场的软件是什么时候打开、退出的（照片按这段时间找）。"""
        self._run("UPDATE sessions SET opened=?, closed=? WHERE id=?", (opened, closed, sid))

    def session(self, sid: str) -> dict | None:
        row = self._one("SELECT * FROM sessions WHERE id=?", (sid,))
        if row is not None:
            self._name_worlds(row)
        return row

    # ---------- 房间事件 ----------
    def add_event(self, sid: str, kind: str, name: str, ts: float, count: int = 0) -> int:
        """`kind`：world 换到某个世界 / join、leave 别人进出。"""
        return self._run("INSERT INTO events(session, ts, kind, name, count) VALUES(?,?,?,?,?)",
                         (sid, ts, kind, name, count))

    def set_event_count(self, event: int, count: int) -> None:
        self._run("UPDATE events SET count=? WHERE id=?", (count, event))

    def set_event_members(self, event: int, names: Sequence[str]) -> None:
        """进房时本来就在的人（只有开了「记进会话历史」才会写）。"""
        self._run("UPDATE events SET members=? WHERE id=?",
                  (json.dumps(list(names), ensure_ascii=False) if names else "", event))

    def room_people(self, sid: str, visit: int) -> dict:
        """某次进房见到过谁，见 `rosters`。"""
        return rosters(self.events(sid)).get(visit) or {"here": [], "joined": [], "left": []}

    def present_at(self, sid: str, ts: float) -> list[str] | None:
        """`ts` 那一刻房间里有谁（按存下的进出记录回放）。没有记录就是 None。"""
        here: dict[str, None] | None = None
        for event in self.events(sid):
            if event["ts"] > ts:
                break
            if event["kind"] == "world":
                here = {}
                if event["members"]:
                    try:
                        here = dict.fromkeys(str(n) for n in json.loads(event["members"]))
                    except (ValueError, TypeError):
                        here = {}
            elif here is None:
                continue
            elif event["kind"] == "join":
                here[event["name"]] = None
            elif event["kind"] == "leave":
                here.pop(event["name"], None)
        return None if here is None else list(here)

    def set_vrc(self, pid: int, name: str) -> None:
        """把这个声音绑到一个 VRChat 名字上。"""
        self._run("UPDATE people SET vrc=? WHERE id=?", ((name or "").strip()[:60], pid))

    def events(self, sid: str) -> list[dict]:
        return self._rows("SELECT * FROM events WHERE session=? ORDER BY ts, id", (sid,))

    def world_segments(self, sid: str) -> list[dict]:
        """本场依次待过的世界：{id, world, start, end, lines, people}。"""
        return self.world_segments_many([sid]).get(sid, [])

    def world_segments_many(self, sids: Sequence[str]) -> dict[str, list[dict]]:
        """一次查很多场的 `world_segments`；没有进房记录的场次不在结果里。"""
        visits: dict[str, list[dict]] = {}
        times: dict[str, list[float]] = {}
        ended: dict[str, float] = {}
        with self._reading():
            for marks, part in _batches(sids):
                for e in self._rows("SELECT * FROM events WHERE kind='world' AND session IN "
                                    f"({marks}) ORDER BY ts, id", part):
                    visits.setdefault(e["session"], []).append(e)
            for marks, part in _batches(list(visits)):
                for r in self._rows(f"SELECT session, ts FROM lines WHERE session IN ({marks})",
                                    part):
                    times.setdefault(r["session"], []).append(r["ts"])
                for r in self._rows(f"SELECT id, ended FROM sessions WHERE id IN ({marks})", part):
                    ended[r["id"]] = float(r["ended"])
        return {sid: _segments(found, times.get(sid, []), ended.get(sid, 0.0))
                for sid, found in visits.items()}

    def _name_worlds(self, *items: dict) -> None:
        """有进房记录时：自动名用说话最多的那个世界，`worlds` 是去过几个。"""
        names: dict[str, dict[str, None]] = {}
        with self._reading():
            for marks, part in _batches([item["id"] for item in items]):
                for r in self._rows("SELECT session, name FROM events WHERE kind='world' AND "
                                    f"session IN ({marks}) ORDER BY ts, id", part):
                    names.setdefault(r["session"], {})[r["name"]] = None
            # 只待过一个世界的不用数句数；换过世界的才要按时间段分
            moved = self.world_segments_many([s for s, found in names.items() if len(found) > 1])
        for item in items:
            sid = item["id"]
            if sid not in names:
                continue
            if sid not in moved:
                item["world"], item["worlds"] = next(iter(names[sid])), 1
                continue
            totals: dict[str, int] = {}
            for seg in moved[sid]:
                totals[seg["world"]] = totals.get(seg["world"], 0) + seg["lines"]
            item["world"] = max(totals, key=lambda name: totals[name])
            item["worlds"] = len(totals)

    @staticmethod
    def session_uid(row: dict) -> str:
        """一场会话跨机器的唯一标识：导入的沿用原来的，本机录的由 id 和开始时刻推出。"""
        return row.get("uid") or f"{row['id']}-{round(float(row['started']) * 1000)}"

    def has_session_uid(self, uid: str) -> bool:
        return any(self.session_uid(r) == uid for r in
                   self._rows("SELECT id, started, uid FROM sessions"))

    def import_session(self, meta: dict, lines: Sequence[dict],
                       people: dict[str, str]) -> str:
        """把导出包里的一场会话整场写进来（一个事务，失败不留残渣）。

        `people` 是 包内人物键 -> 名字；导入的人只有名字，不进声纹库、没有声纹。
        每个 `lines` 项：ts/channel/src/dst/seconds/person(键或 None)/how/status/parts，
        可带 `wav`（16 kHz 单声道 16-bit 的整个 wav 文件字节，或返回它的函数）。编号一律重新发。
        """
        started = _moment(meta["started"])
        base = time.strftime("%Y%m%d-%H%M%S", time.localtime(started))
        with self._lock:
            sid, n = base, 1
            while self._one("SELECT id FROM sessions WHERE id=?", (sid,)):
                n += 1
                sid = f"{base}-{n}"
            try:
                with self._db:
                    self._import_rows(sid, meta, lines, people)
            except BaseException:
                shutil.rmtree(self.root / "audio" / sid, ignore_errors=True)
                raise
        return sid

    def _import_rows(self, sid: str, meta: dict, lines: Sequence[dict],
                     people: dict[str, str]) -> None:
        started = _moment(meta["started"])
        ended = max(_moment(meta.get("ended") or started), started)
        self._db.execute(
            "INSERT INTO sessions(id, started, ended, title, number, uid, world) "
            "VALUES(?,?,?,?,?,?,?)",
            (sid, started, ended, str(meta.get("title") or "")[:200], self._next_number(),
             str(meta.get("uid") or ""), str(meta.get("world") or "")[:200]))
        # 只认换世界的记录：别人的进出不随导出包走
        for visit in list(meta.get("visits") or [])[:1000]:
            self._db.execute(
                "INSERT INTO events(session, ts, kind, name, count) VALUES(?,?,'world',?,?)",
                (sid, _moment(visit["ts"]), str(visit["name"])[:200],
                 max(0, int(visit.get("count") or 0))))
        mapped: dict[str, int] = {}
        top = self._db.execute("SELECT COALESCE(MAX(number),0) AS n FROM people").fetchone()["n"]
        for key, name in people.items():
            top += 1
            cursor = self._db.execute(
                "INSERT INTO people(name, number, library, session, created) VALUES(?,?,0,?,?)",
                (str(name or "").strip()[:40], top, sid, time.time()))
            mapped[str(key)] = int(cursor.lastrowid or 0)
        for item in lines:
            parts = []
            for part in item.get("parts") or []:
                part = {k: v for k, v in part.items() if k != "vec"}
                if part.get("person") is not None:
                    part["person"] = mapped.get(str(part["person"]))
                parts.append(part)
            person = mapped.get(str(item["person"])) if item.get("person") is not None else None
            ts = _moment(item["ts"])
            seconds = float(item.get("seconds") or 0.0)
            if not 0 <= seconds < 86400:
                seconds = 0.0
            line = self.claim_line()
            self._db.execute(
                "INSERT INTO lines(id, session, ts, channel, src, dst, seconds, person, how, "
                "status, parts) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (line, sid, ts, str(item["channel"]), str(item.get("src") or ""),
                 str(item.get("dst") or ""), seconds, person, str(item.get("how") or ""),
                 str(item.get("status") or ""),
                 json.dumps(parts, ensure_ascii=False) if parts else ""))
            wav = item.get("wav")
            wav = wav() if callable(wav) else wav          # 可以是按需取字节的函数
            if wav:
                relative = f"audio/{sid}/{line}{item.get('suffix') or '.wav'}"
                path = self.file(relative)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(wav)
                self._db.execute("UPDATE lines SET audio=?, audio_bytes=? WHERE id=?",
                                 (relative, len(wav), line))
            ended = max(ended, ts + seconds)
        self._db.execute("UPDATE sessions SET ended=? WHERE id=?", (ended, sid))

    def sessions(self, person: int | None = None, since: float = 0.0,
                 search: str = "", favorite: bool = False,
                 detail: bool = True, hits: bool = False) -> list[dict]:
        """会话卡片要的全部汇总，新的在前。`search` 找会话名、编号、人名、原文和译文；
        `hits=True` 时多给 `hits` / `hit`（见 `_add_hits`，要把对得上的会话整场扫一遍）。

        `detail=False` 不带 `shares` / `voices` / `sample`（要扫每一句）：列表只给
        实际显示的那几场用 `add_details` 补上，会话多了也不卡界面。
        """
        where = ["s.started >= ?"]
        args: list[object] = [since]
        if favorite:
            where.append("s.pinned=1")
        if person is not None:
            where.append("EXISTS(SELECT 1 FROM lines l WHERE l.session=s.id AND l.person=?)")
            args.append(person)
        text = (search or "").strip()
        if text:
            like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            found = ["s.title LIKE ? ESCAPE '\\'",
                     "s.summary LIKE ? ESCAPE '\\'",
                     "s.world LIKE ? ESCAPE '\\'",
                     "EXISTS(SELECT 1 FROM events e WHERE e.session=s.id AND e.kind='world' "
                     "AND e.name LIKE ? ESCAPE '\\')",
                     "EXISTS(SELECT 1 FROM lines l WHERE l.session=s.id AND "
                     "(l.src LIKE ? ESCAPE '\\' OR l.dst LIKE ? ESCAPE '\\'))",
                     "EXISTS(SELECT 1 FROM lines l JOIN people p ON p.id=l.person "
                     "WHERE l.session=s.id AND p.name LIKE ? ESCAPE '\\')"]
            args += [like] * 7
            digits = text.removeprefix("#").strip()
            if digits.isascii() and digits.isdigit() and len(digits) < 10:
                found.append("s.number=?")
                args.append(int(digits))
            where.append("(" + " OR ".join(found) + ")")
        with self._reading():
            out = self._rows(f"SELECT s.* FROM sessions s WHERE {' AND '.join(where)} "
                             "ORDER BY s.started DESC", args)
            counts: dict[str, dict] = {}
            for marks, part in _batches([item["id"] for item in out]):
                for r in self._rows(
                        "SELECT session, COUNT(*) AS lines, "
                        "COALESCE(SUM(audio_bytes),0) AS bytes, "
                        "COALESCE(SUM(audio<>''),0) AS recorded FROM lines "
                        f"WHERE session IN ({marks}) GROUP BY session", part):
                    counts[r.pop("session")] = r
            for item in out:
                item.update(counts.get(item["id"]) or {"lines": 0, "bytes": 0, "recorded": 0})
            if text and hits:
                self._add_hits(out, like)
            self._name_worlds(*out)
            if detail:
                self.add_details(out)
        return out

    def _add_hits(self, items: Sequence[dict], like: str) -> None:
        """搜字时：每场有几句对得上（`hits`）、最近的一句是什么（`hit`：原文、译文）。"""
        found: dict[str, dict] = {}
        for marks, part in _batches([item["id"] for item in items]):
            for r in self._rows(
                    "SELECT session, COUNT(*) AS hits, MAX(id), src, dst FROM lines "
                    f"WHERE session IN ({marks}) AND (src LIKE ? ESCAPE '\\' "
                    "OR dst LIKE ? ESCAPE '\\') GROUP BY session", [*part, like, like]):
                found[r["session"]] = r
        for item in items:
            row = found.get(item["id"])
            item["hits"] = row["hits"] if row else 0
            item["hit"] = (row["src"], row["dst"]) if row else ("", "")

    def add_details(self, items: Sequence[dict]) -> None:
        """给 `sessions(detail=False)` 出来的会话就地补上 `shares` / `voices` / `sample`。"""
        # 同一线程正写到一半（导入时回调里来读）：清记号会把人家的事务提前提交，
        # 读到的也可能要回滚——当场算，不碰缓存。别的线程写得慢、等不到时也一样
        writing = self._lock.mine()
        with self._reading():
            cache: dict[str, dict] = {}
            if not writing and self._lock.acquire(timeout=TOUCH_WAIT_S):
                try:
                    self._forget_touched()
                    cache = self._details
                finally:
                    self._lock.release()
            ids = [item["id"] for item in items if item["id"] not in cache]
            shares = self._shares_many(ids)
            voices = self._voices_many(ids)
            for sid in ids:
                cache[sid] = {
                    "shares": shares.get(sid, []), "voices": voices.get(sid, []),
                    "sample": [row["src"] for row in self._rows(     # 卡片上猜语言用
                        "SELECT src FROM lines WHERE session=? ORDER BY ts, id LIMIT 40",
                        (sid,))]}
            for item in items:
                item.update(cache[item["id"]])

    def _forget_touched(self) -> None:
        """上次之后动过的会话丢掉缓存；人物改名、编号变了会影响每一场，全丢。"""
        touched = {row["session"] for row in self._rows("SELECT session FROM temp.touched")}
        if not touched:
            return
        before = self._db.total_changes
        self._run("DELETE FROM temp.touched")
        self._own_changes += self._db.total_changes - before
        if "*" in touched:
            self._details.clear()
        for sid in touched:
            self._details.pop(sid, None)

    def totals(self, sids: Sequence[str] | None = None) -> tuple[int, int]:
        """(句数, 录音字节)：这些会话的合计，`None` = 全部。"""
        if sids is None:
            row = self._one("SELECT COUNT(*) AS n, COALESCE(SUM(audio_bytes),0) AS b FROM lines")
        else:
            marks = ",".join("?" * len(sids)) or "NULL"
            row = self._one("SELECT COUNT(*) AS n, COALESCE(SUM(audio_bytes),0) AS b FROM lines "
                            f"WHERE session IN ({marks})", list(sids))
        return int((row or {}).get("n") or 0), int((row or {}).get("b") or 0)

    def shares(self, sid: str) -> list[dict]:
        """本场各人说了多少：`person` 为 None 且 `channel` 为 mic 的是我，其余 None 是未标记。"""
        return self._shares_many([sid]).get(sid, [])

    def _shares_many(self, sids: Sequence[str]) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for marks, part in _batches(sids):
            for row in self._rows(
                    "SELECT l.session, "
                    "CASE WHEN l.channel='mic' THEN 'me' WHEN p.number>0 THEN 'person' "
                    "ELSE 'unknown' END AS kind, CASE WHEN p.number>0 THEN p.id END AS person, "
                    "CASE WHEN p.number>0 THEN p.name ELSE '' END AS name, "
                    "COALESCE(p.number,0) AS number, "
                    "COUNT(*) AS lines, SUM(l.seconds) AS seconds "
                    "FROM lines l LEFT JOIN people p ON p.id=l.person "
                    f"WHERE l.session IN ({marks}) GROUP BY l.session, 2, 3 "
                    "ORDER BY l.session, lines DESC, 2, 3", part):
                out.setdefault(row.pop("session"), []).append(row)
        return out

    def voices(self, sid: str) -> list[tuple[float, list[tuple[str, int]]]]:
        """本场每一句是谁说的：`(时刻, [(kind, 人物号)])`，kind 同 `shares`。

        没标整句、但切出的段标了人的，算在那几个人头上；还有段没标就再带一个未标记。
        """
        return self._voices_many([sid]).get(sid, [])

    def _voices_many(self, sids: Sequence[str]) \
            -> dict[str, list[tuple[float, list[tuple[str, int]]]]]:
        known = {r["id"] for r in self._rows("SELECT id FROM people WHERE number>0")}
        out: dict[str, list[tuple[float, list[tuple[str, int]]]]] = {}
        rows: list = []
        with self._reading() as db:         # 要扫每一句：直接用游标的行，不逐行转成字典
            for marks, batch in _batches(sids):
                rows += db.execute(
                    "SELECT session, ts, channel, person, parts FROM lines "
                    f"WHERE session IN ({marks}) ORDER BY session, ts, id", batch).fetchall()
        for session, ts, channel, person, raw in rows:
            if channel == "mic":
                found = [("me", 0)]
            elif person in known:
                found = [("person", person)]
            elif not raw:
                found = [("unknown", 0)]
            else:
                parts = self._decode({"parts": raw})["parts"]
                ids = dict.fromkeys(p.get("person") for p in parts if p.get("person") in known)
                found = [("person", pid) for pid in ids]
                if not found or any(p.get("kind") == "voice" and p.get("person") not in known
                                    for p in parts):
                    found.append(("unknown", 0))
            out.setdefault(session, []).append((ts, found))
        return out

    def rename_session(self, sid: str, title: str) -> None:
        """空串 = 回到自动起的名字。"""
        self._run("UPDATE sessions SET title=? WHERE id=?", (title.strip(), sid))

    def set_summary(self, sid: str, text: str) -> None:
        self._run("UPDATE sessions SET summary=? WHERE id=?", (text.strip(), sid))

    def set_world(self, sid: str, world: str) -> None:
        """会话的自动名：只记第一个，之后换世界不改。"""
        self._run("UPDATE sessions SET world=? WHERE id=? AND world=''", (world.strip(), sid))

    def set_pinned(self, sid: str, pinned: bool) -> None:
        self._run("UPDATE sessions SET pinned=? WHERE id=?", (int(pinned), sid))

    def delete_session(self, sid: str) -> None:
        with self._lock:
            for row in self._rows("SELECT audio FROM lines WHERE session=?", (sid,)):
                self._remove_file(row["audio"])
            self._run("DELETE FROM lines WHERE session=?", (sid,))
            self._run("DELETE FROM events WHERE session=?", (sid,))
            self._run("DELETE FROM sessions WHERE id=?", (sid,))
            self._drop_orphans()
        shutil.rmtree(self.root / "audio" / sid, ignore_errors=True)

    def _drop_orphans(self) -> None:
        """没进声纹库、又没有任何一句指着他的人：连声纹带试听片段一起删。"""
        rows = self._rows(
            "SELECT id FROM people p WHERE library=0 AND NOT EXISTS("
            "SELECT 1 FROM lines l WHERE l.person=p.id)")
        used = {part.get("person")
                for r in self._rows("SELECT parts FROM lines WHERE parts<>''")
                for part in self._decode(r)["parts"]}
        for row in rows:
            if row["id"] not in used:
                self.delete_person(row["id"])

    # ---------- 句子 ----------
    def _newest_line(self) -> int:
        """库里用过的最大句号（删掉的也算）。"""
        row = self._one("SELECT MAX((SELECT COALESCE(MAX(id),0) FROM lines), COALESCE((SELECT seq "
                        "FROM sqlite_sequence WHERE name='lines'),0)) AS n")
        return int(row["n"]) if row else 0

    def claim_line(self) -> int:
        """先占一个句号，过后交给 `add_line`：不用等写完就知道是第几句。"""
        with self._line_lock:
            self._last_line += 1
            return self._last_line

    def add_line(self, sid: str, channel: str, src: str, ts: float | None = None,
                 seconds: float = 0.0, line: int = 0) -> int:
        """`line`：`claim_line` 占好的句号；不给就现占一个。返回真正用上的。"""
        now = time.time() if ts is None else float(ts)
        sql = "INSERT INTO lines(id, session, ts, channel, src, seconds) VALUES(?,?,?,?,?,?)"
        with self._lock:
            line = line or self.claim_line()
            try:
                self._run(sql, (line, sid, now, channel, src, seconds))
            except sqlite3.IntegrityError:      # 另开的一个 LCSAY 用同一个库，抢先占了
                with self._line_lock:
                    self._last_line = max(self._last_line, self._newest_line())
                line = self.claim_line()
                self._run(sql, (line, sid, now, channel, src, seconds))
            self._run("UPDATE sessions SET ended=MAX(ended, ?) WHERE id=?", (now + seconds, sid))
        return line

    def add_translation(self, line: int, dst: str) -> None:
        """一段音频可能拆成几句分别翻译：按到达顺序接在一起。"""
        text = (dst or "").strip()
        if text:
            self._run("UPDATE lines SET dst = CASE WHEN dst='' THEN ? ELSE dst || ' ' || ? END "
                      "WHERE id=?", (text, text, line))

    def save_audio(self, line: int, pcm: np.ndarray, fmt: str = "wav") -> str:
        row = self.line(line)
        if row is None:
            return ""
        path = recordings.save(self.root / "audio" / str(row["session"]), str(line), pcm, fmt)
        relative = f"audio/{row['session']}/{path.name}"
        size = path.stat().st_size
        self._run("UPDATE lines SET audio=?, audio_bytes=?, seconds=? WHERE id=?",
                  (relative, size, len(pcm) / RATE, line))
        return relative

    def settle(self, line: int, lead: float, seconds: float) -> None:
        """声音掐头去尾之后：真正开口的时刻往后挪 `lead` 秒，时长也改准。"""
        self._run("UPDATE lines SET ts=ts+?, seconds=? WHERE id=?", (lead, seconds, line))

    def load_audio(self, line: int) -> np.ndarray | None:
        row = self.line(line)
        if row is None or not row["audio"]:
            return None
        try:
            return recordings.read(self.audio_file(row["audio"]))
        except OSError as exc:
            log.info("读录音失败：%s", exc)
            return None

    def line(self, line: int) -> dict | None:
        row = self._one("SELECT * FROM lines WHERE id=?", (line,))
        return None if row is None else self._decode(row)

    def lines(self, sid: str) -> list[dict]:
        return [self._decode(r) for r in
                self._rows("SELECT * FROM lines WHERE session=? ORDER BY ts, id", (sid,))]

    @staticmethod
    def _decode(row: dict) -> dict:
        try:
            row["parts"] = json.loads(row["parts"]) if row["parts"] else []
        except ValueError:
            row["parts"] = []
        return row

    def update_line(self, line: int, **fields: Any) -> None:
        if not fields:
            return
        unknown = set(fields) - set(LINE_FIELDS)
        if unknown:
            raise ValueError(f"不能改这些字段：{unknown}")
        if "parts" in fields:
            fields["parts"] = (json.dumps(fields["parts"], ensure_ascii=False)
                               if fields["parts"] else "")
        names = ", ".join(f"{key}=?" for key in fields)
        self._run(f"UPDATE lines SET {names} WHERE id=?", (*fields.values(), line))

    # ---------- 人物 ----------
    def new_person(self, sid: str = "") -> int:
        return self._run("INSERT INTO people(session, created) VALUES(?,?)", (sid, time.time()))

    def person(self, pid: int) -> dict | None:
        return self._one("SELECT * FROM people WHERE id=?", (pid,))

    def people(self) -> list[dict]:
        return self._rows("SELECT * FROM people ORDER BY number, id")

    def library(self) -> list[dict]:
        out = self._rows(
            "SELECT p.*, (SELECT COUNT(*) FROM prints r WHERE r.person=p.id) AS prints, "
            "(SELECT COUNT(*) FROM lines l WHERE l.person=p.id) AS lines "
            "FROM people p WHERE library=1 ORDER BY name='', name, number")
        return out

    def session_people(self, sid: str, lines: Sequence[dict] | None = None) -> list[dict]:
        """本场出现过（整句或切出段）且已经有编号的人，按首次出现排序。

        `lines`：已经读好的本场全部句子（`lines(sid)` 的结果），给了就不再查一遍。"""
        seen: dict[int, dict] = {}
        if lines is None:                           # 只取这两列：整行还带着声纹向量
            lines = [self._decode(row) for row in self._rows(
                "SELECT person, parts FROM lines WHERE session=? ORDER BY ts, id", (sid,))]
        for line in lines:
            ids = [line["person"]] + [part.get("person") for part in line["parts"]]
            for position, pid in enumerate(ids):
                if not pid:
                    continue
                entry = seen.setdefault(pid, {"lines": 0, "pieces": 0})
                entry["lines" if position == 0 else "pieces"] += 1
        out = []
        for pid, counts in seen.items():
            row = self.person(pid)
            if row is not None and row["number"] > 0:
                out.append({**row, **counts})
        return out

    def show_person(self, pid: int) -> int:
        """给这个人发编号（从此界面上看得见）。已经有了就原样返回。"""
        with self._lock:
            row = self.person(pid)
            if row is None:
                return 0
            if row["number"] > 0:
                return int(row["number"])
            top = self._one("SELECT COALESCE(MAX(number),0) AS n FROM people")
            number = int((top or {}).get("n") or 0) + 1
            self._run("UPDATE people SET number=? WHERE id=?", (number, pid))
        return number

    def person_by_vrc(self, name: str) -> dict | None:
        """绑了这个 VRChat 名字的人；没有就找用户自己起了同样名字、还没绑的。"""
        return self._one("SELECT * FROM people WHERE vrc=? OR (vrc='' AND name=?) "
                         "ORDER BY vrc='', id LIMIT 1", (name, name))

    def tagged_lines(self, pid: int) -> int:
        """看着名牌认出来的有几句是他。"""
        row = self._one("SELECT COUNT(*) AS n FROM lines WHERE person=? AND how='tag'", (pid,))
        return int(row["n"]) if row else 0

    def heard_lines(self, count: int) -> list[dict]:
        """最近自动认出是谁、声纹也留着的句子（用户指认的不在内），新的在前。"""
        return self._rows(
            "SELECT id, session, person, how, status, score, seconds, vec FROM lines "
            "WHERE vec IS NOT NULL AND person IS NOT NULL AND how IN ('auto','tag','room') "
            "ORDER BY id DESC LIMIT ?",
            (count,))

    def recent_lines(self, pid: int, sid: str, count: int) -> list[int]:
        """他这一场最近说的几句（句号）。"""
        return [row["id"] for row in self._rows(
            "SELECT id FROM lines WHERE person=? AND session=? ORDER BY id DESC LIMIT ?",
            (pid, sid, count))]

    def new_tagged_person(self, name: str, sid: str) -> int:
        """名牌上看到的人：有名字、有编号。有了声纹、说得够多才进声纹库。"""
        with self._lock:
            pid = self.new_person(sid)
            self._run("UPDATE people SET name=?, vrc=? WHERE id=?", (name, name, pid))
            self.show_person(pid)
        return pid

    def rename_person(self, pid: int, name: str) -> None:
        """起了名字的人进声纹库。"""
        text = (name or "").strip()[:40]
        with self._lock:
            self.show_person(pid)
            self._run("UPDATE people SET name=?, library=MAX(library, ?) WHERE id=?",
                      (text, int(bool(text)), pid))

    def set_person_session(self, pid: int, sid: str) -> None:
        """这个人算哪一场见过的（空串 = 不再算任何一场，回头补标时不会拿他比）。"""
        self._run("UPDATE people SET session=? WHERE id=?", (sid, pid))

    def set_library(self, pid: int, on: bool = True) -> None:
        self._run("UPDATE people SET library=? WHERE id=?", (int(on), pid))

    def merge_people(self, source: int, target: int) -> None:
        if source == target or self.person(target) is None:
            return
        with self._lock:
            row = self.person(source)
            if row is None:
                return
            self.show_person(target)
            self._run("UPDATE lines SET person=? WHERE person=?", (target, source))
            self._run("UPDATE prints SET person=? WHERE person=?", (target, source))
            self._replace_in_parts(source, target)
            if row["library"]:
                self.set_library(target)
            self._run("DELETE FROM people WHERE id=?", (source,))

    def delete_person(self, pid: int) -> None:
        with self._lock:
            for row in self.prints(pid):
                self.delete_print(row["id"])
            self._run("UPDATE lines SET person=NULL, how='' WHERE person=?", (pid,))
            self._replace_in_parts(pid, None)
            self._run("DELETE FROM people WHERE id=?", (pid,))

    def prune_unnamed(self, keep_days: int, now: float | None = None) -> int:
        """删掉超过 `keep_days` 天、没起名也没进声纹库的声音；返回删了几个。0 = 不删。"""
        if keep_days <= 0:
            return 0
        cutoff = (time.time() if now is None else now) - keep_days * DAY_S
        with self._lock:
            stale = [r["id"] for r in self._rows(
                "SELECT id FROM people WHERE name='' AND library=0 AND created<?", (cutoff,))]
            for pid in stale:
                self.delete_person(pid)
        return len(stale)

    def _replace_in_parts(self, old: int, new: int | None) -> None:
        for row in self._rows("SELECT id, parts FROM lines WHERE parts<>''"):
            parts = self._decode(row)["parts"]
            hit = False
            for part in parts:
                if part.get("person") == old:
                    part["person"] = new
                    if new is None:
                        part["how"] = ""
                    hit = True
            if hit:
                self.update_line(row["id"], parts=parts)

    def person_totals(self, pid: int) -> tuple[int, float]:
        row = self._one("SELECT COUNT(*) AS n, COALESCE(SUM(seconds),0) AS s FROM lines "
                        "WHERE person=?", (pid,))
        return (int(row["n"]), float(row["s"])) if row else (0, 0.0)

    # ---------- 声纹 ----------
    def add_print(self, pid: int, vec: np.ndarray, *, source: str = "auto", session: str = "",
                  line: int | None = None, start: int = 0, stop: int = 0,
                  seconds: float = 0.0, clip: np.ndarray | None = None) -> int:
        with self._lock:
            new = self._run(
                "INSERT INTO prints(person, vec, source, session, line, start, stop, seconds, "
                "created) VALUES(?,?,?,?,?,?,?,?,?)",
                (pid, pack_vec(vec), source, session, line, start, stop, seconds, time.time()))
            if clip is not None and len(clip):
                relative = f"voices/{new}.wav"
                write_wav(self.file(relative), clip)
                self._run("UPDATE prints SET audio=? WHERE id=?", (relative, new))
        return new

    def meta(self, key: str, default: str = "") -> str:
        row = self._one("SELECT value FROM meta WHERE key=?", (key,))
        return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        self._run("INSERT INTO meta(key, value) VALUES(?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def set_print_person(self, print_id: int, pid: int) -> None:
        self._run("UPDATE prints SET person=? WHERE id=?", (pid, print_id))

    def set_print_vec(self, print_id: int, vec: np.ndarray) -> None:
        self._run("UPDATE prints SET vec=? WHERE id=?", (pack_vec(vec), print_id))

    def drop_line_vectors(self) -> None:
        """换了声纹模型：旧模型算的声纹（整句的和多人句里各段的）都作废。"""
        with self._lock:
            self._run("UPDATE lines SET vec=NULL WHERE vec IS NOT NULL")
            for row in self._rows("SELECT id, parts FROM lines WHERE parts<>''"):
                try:
                    parts = json.loads(row["parts"])
                except ValueError:
                    continue
                if any(isinstance(p, dict) and p.get("vec") for p in parts):
                    for p in parts:
                        if isinstance(p, dict):
                            p.pop("vec", None)
                    self._run("UPDATE lines SET parts=? WHERE id=?",
                              (json.dumps(parts, ensure_ascii=False), row["id"]))

    def prints(self, pid: int | None = None) -> list[dict]:
        if pid is None:
            return self._rows("SELECT * FROM prints ORDER BY id")
        return self._rows("SELECT * FROM prints WHERE person=? ORDER BY id", (pid,))

    def delete_print(self, print_id: int) -> None:
        with self._lock:
            row = self._one("SELECT audio FROM prints WHERE id=?", (print_id,))
            if row:
                self._remove_file(row["audio"])
            self._run("DELETE FROM prints WHERE id=?", (print_id,))

    def delete_prints_from(self, line: int, start: int = 0, stop: int = 0) -> int:
        """撤销某句（或其中一段，按采样点区间有重叠算）贡献过的声纹。返回删了几条。"""
        hit = 0
        with self._lock:
            for row in self._rows("SELECT id, start, stop FROM prints WHERE line=?", (line,)):
                whole = stop <= 0 or row["stop"] <= 0
                if whole or (row["start"] < stop and start < row["stop"]):
                    self.delete_print(row["id"])
                    hit += 1
        return hit

    # ---------- 清理 ----------
    def audio_bytes(self) -> int:
        row = self._one("SELECT COALESCE(SUM(audio_bytes),0) AS n FROM lines")
        return int(row["n"]) if row else 0

    @staticmethod
    def _squeezable(fmt: str) -> str:
        """还能压成 `fmt` 的旧录音，写成 SQL 条件。"""
        return " OR ".join(f"audio LIKE '%{suffix}'" for suffix in recordings.sources(fmt)) or "0"

    def squeezable(self, fmt: str) -> tuple[int, int, float]:
        """还能压成 `fmt` 的旧录音：(句数, 字节数, 秒数)。"""
        row = self._one("SELECT COUNT(*) AS n, COALESCE(SUM(audio_bytes),0) AS b, "
                        "COALESCE(SUM(seconds),0) AS s FROM lines "
                        f"WHERE {self._squeezable(fmt)}") or {"n": 0, "b": 0, "s": 0}
        return int(row["n"]), int(row["b"]), float(row["s"])

    def squeeze(self, fmt: str, pace: Callable[[int, float], None] | None = None,
                cancel: Callable[[], bool] | None = None,
                out: Squeezed | None = None) -> Squeezed:
        """把旧录音压成 `fmt`。随时能停，停在哪都不丢录音，下次接着压。

        一句一句来：写好新文件、读回来核对、库里改名，最后才删原文件。每压完一句调一次
        `pace(原文件字节数, 用了几秒)`，歇多久由它定。
        """
        out = Squeezed() if out is None else out
        stuck: list[Path] = []
        last = 0
        while rows := self._rows(                # 一次只取一小批，读库的人不用等
                f"SELECT id, audio, audio_bytes FROM lines WHERE id>? AND "
                f"({self._squeezable(fmt)}) ORDER BY id LIMIT 200", (last,)):
            for row in rows:
                if cancel is not None and cancel():
                    out.cancelled = True
                    break
                began = time.monotonic()
                last = row["id"]
                old = self.file(row["audio"])
                size = self._squeeze_one(row, old, fmt)
                if size:
                    out.done += 1
                    out.freed += int(row["audio_bytes"]) - size
                    if not self._unlinked(old):
                        stuck.append(old)
                else:
                    out.kept += 1
                if pace is not None:
                    pace(int(row["audio_bytes"]), time.monotonic() - began)
            if out.cancelled:
                break
        for path in stuck:                       # 刚才正在回放，删不掉的
            if not self._unlinked(path):
                log.info("压缩后原录音没删掉：%s", path.name)
        return out

    @staticmethod
    def _unlinked(path: Path) -> bool:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            return False
        return True

    def _squeeze_one(self, row: dict, old: Path, fmt: str) -> int:
        """压一句，返回新文件的字节数；0 = 没动。"""
        form = recordings.FORMATS[fmt]
        new = old.with_suffix(form.suffix)
        try:
            raw = old.read_bytes()
            before = recordings.decode(raw, old.suffix)
            data = recordings.encode(before, fmt)
            if len(data) >= len(raw) or not recordings.same_sound(
                    before, recordings.decode(data, form.suffix), exact=fmt == "flac"):
                return 0
            recordings.write(new, data)
        except (OSError, RuntimeError, ValueError, ImportError) as exc:
            log.info("这句录音没压缩：%s（%s）", row["audio"], exc)
            return 0
        relative = str(Path(row["audio"]).with_suffix(form.suffix).as_posix())
        with self._lock, self._db:
            changed = self._db.execute(
                "UPDATE lines SET audio=?, audio_bytes=? WHERE id=? AND audio=?",
                (relative, len(data), row["id"], row["audio"])).rowcount
        if not changed:                          # 压的时候这句被清理或删掉了
            self._unlinked(new)
            return 0
        return len(data)

    def _drop_audio(self, rows: Iterable[dict]) -> int:
        freed = 0
        for row in rows:
            self._remove_file(row["audio"])
            self._run("UPDATE lines SET audio='', audio_bytes=0 WHERE id=?", (row["id"],))
            freed += int(row["audio_bytes"])
        return freed

    def purge(self, keep_days: int, max_bytes: int, now: float | None = None) -> int:
        """按保留天数（0 = 永久）与总容量删录音，收藏的会话不动。返回释放的字节数。"""
        now = time.time() if now is None else now
        query = ("SELECT l.id, l.audio, l.audio_bytes FROM lines l JOIN sessions s "
                 "ON s.id=l.session WHERE l.audio<>'' AND s.pinned=0")
        freed = 0
        with self._lock:
            if keep_days > 0:
                freed += self._drop_audio(
                    self._rows(query + " AND s.ended < ?", (now - keep_days * DAY_S,)))
            if max_bytes > 0:
                over = self.audio_bytes() - max_bytes
                if over > 0:
                    victims = []
                    for row in self._rows(query + " ORDER BY l.ts"):
                        if over <= 0:
                            break
                        victims.append(row)
                        over -= int(row["audio_bytes"])
                    freed += self._drop_audio(victims)
            # 没进声纹库的人，声纹最多留一个保留期（录音永久保留时按 30 天）
            stale = now - (keep_days or 30) * DAY_S
            for row in self._rows(
                    "SELECT r.id FROM prints r JOIN people p ON p.id=r.person "
                    "WHERE p.library=0 AND r.created < ?", (stale,)):
                self.delete_print(row["id"])
        folder = self.root / "audio"
        if folder.is_dir():
            for child in folder.iterdir():
                try:
                    child.rmdir()                  # 只删得掉空目录
                except OSError:
                    pass
        return freed
