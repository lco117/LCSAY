"""会话历史的导出包与导入：纯逻辑，不依赖界面。

包是一个 zip：

    manifest.json                    格式版本、导出时间、各场摘要
    sessions/s001/session.json       一场的元信息、人物（只有名字）、每一句
    sessions/s001/transcript.md      给人看的文字稿
    sessions/s001/audio/0001.*       每句录音（仅「含录音」；json 里写相对路径）

声纹（`vec`、`score`、声纹库）一律不进包；导入的人只有名字，不进声纹库。
"""

from __future__ import annotations

import json
import logging
import lzma
import os
import re
import sqlite3
import time
import zipfile
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import recordings
from .history_store import HistoryStore

log = logging.getLogger("history_io")

#: 2 = 有不是 WAV 的录音。全是 WAV 或不含录音时仍写 1，旧版本也能导入
FORMAT = 2
SUFFIX = ".lcsay.zip"
MAX_JSON = 128 * 1024 * 1024          # 单个 json 解压后的上限（防压缩炸弹）
MAX_WAV = 512 * 1024 * 1024
_DIR = re.compile(r"^s\d{1,6}$")
_AUDIO = re.compile(r"^\d{1,8}(\.wav|\.mp3|\.ogg|\.flac)$")

Progress = Callable[[int, int], None]

#: 坏包能抛出来的东西：压缩数据损坏、加密 / 不认识的压缩方式、字段类型不对、嵌套过深、
#: 数太大、写库失败。一场坏了记进失败列表，别让整个导入中断
_UNREADABLE = (zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, OSError, ValueError,
               TypeError, AttributeError, OverflowError, RuntimeError, sqlite3.Error)


class Cancelled(Exception):
    """用户取消了导出或导入。"""


class PackageError(Exception):
    """包打不开、格式不对或版本太新。"""


@dataclass
class ImportResult:
    imported: list[str] = field(default_factory=list)      # 新建的会话 id
    skipped: int = 0                                       # 本机已有同一场，跳过
    failed: list[tuple[str, str]] = field(default_factory=list)   # (哪一场, 原因)
    bad_audio: int = 0                                     # 格式不对被丢掉的录音
    cancelled: bool = False                                # 中途取消：已导入的整场保留


# ---------------- 导出 ----------------

def package_uid(row: dict) -> str:
    return HistoryStore.session_uid(row)


def estimate_size(store: HistoryStore, sids: Sequence[str] | None, with_audio: bool) -> int:
    """预估包体积（字节）：录音不压缩，文字按每句约 1 KB 估。`sids=None` 表示全部。"""
    lines, audio = store.totals(sids)
    return lines * 1024 + (audio if with_audio else 0)


def _clock(ts: float) -> str:
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(ts)))
    except (OSError, ValueError, OverflowError):
        return "--:--:--"


def render_markdown(session: dict, lines: Sequence[dict], names: dict[str, str],
                    labels: dict[str, str] | None = None) -> str:
    """给人看的文字稿。`labels` 可换掉「我 / 对方 / 说话人」几个词。"""
    word = {"me": "我", "other": "对方", "person": "说话人", "session": "会话", **(labels or {})}
    title = session.get("title") or f"{word['session']} #{session.get('number', '')}".strip()
    started = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(session["started"])))
    out = [f"# {title}", "", started, ""]
    for line in lines:
        if line["channel"] == "mic":
            who = word["me"]
        elif line.get("person") is not None and names.get(str(line["person"])):
            who = names[str(line["person"])]
        elif line.get("person") is not None:
            who = f"{word['person']} {line['person']}"
        else:
            who = word["other"]
        out.append(f"**[{_clock(line['ts'])}] {who}**：{line.get('src') or ''}")
        if line.get("dst"):
            out.append(f"> {line['dst']}")
        out.append("")
    return "\n".join(out)


def _strip_parts(parts: Sequence[dict]) -> list[dict]:
    return [{k: v for k, v in part.items() if k != "vec"} for part in parts or []]


def _person_ids(lines: Sequence[dict]) -> list[int]:
    seen: dict[int, None] = {}
    for line in lines:
        for pid in [line.get("person"), *[p.get("person") for p in line.get("parts") or []]]:
            if pid:
                seen[int(pid)] = None
    return list(seen)


def export_sessions(store: HistoryStore, sids: Sequence[str], dest: str | os.PathLike[str],
                    with_audio: bool, progress: Progress | None = None,
                    cancel: Callable[[], bool] | None = None,
                    labels: dict[str, str] | None = None) -> int:
    """把这些会话写成一个包。返回写进去的会话数。先写临时文件，成功才改名。"""
    target = Path(dest)
    part = target.with_name(target.name + ".part")
    wanted = [(sid, store.session(sid)) for sid in sids]
    batch = [(sid, row) for sid, row in wanted if row is not None]
    total = sum(len(store.lines(sid)) for sid, _ in batch)
    done = 0
    entries: list[dict] = []
    version = 1
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as pack:
            for index, (sid, row) in enumerate(batch, 1):
                folder = f"sessions/s{index:03d}"
                lines = store.lines(sid)
                names: dict[str, str] = {}
                for pid in _person_ids(lines):
                    person = store.person(pid)
                    if person is not None:
                        names[str(pid)] = person["name"]
                out_lines = []
                for number, line in enumerate(lines, 1):
                    if cancel is not None and cancel():
                        raise Cancelled
                    item: dict[str, Any] = {
                        "ts": line["ts"], "channel": line["channel"], "src": line["src"],
                        "dst": line["dst"], "seconds": line["seconds"],
                        "person": None if line["person"] is None else str(line["person"]),
                        "how": line["how"], "status": line["status"],
                        "parts": [{**p, "person": None if p.get("person") is None
                                   else str(p["person"])} for p in _strip_parts(line["parts"])],
                    }
                    if with_audio:
                        path = store.audio_file(line["audio"]) if line["audio"] else None
                        if path is not None and path.is_file():
                            name = f"audio/{number:04d}{path.suffix}"
                            if path.suffix != ".wav":
                                version = FORMAT
                            try:
                                pack.write(path, f"{folder}/{name}", zipfile.ZIP_STORED)
                            except FileNotFoundError:        # 正好这时候被压缩成别的格式了
                                path = store.audio_file(line["audio"])
                                name = f"audio/{number:04d}{path.suffix}"
                                version = FORMAT
                                pack.write(path, f"{folder}/{name}", zipfile.ZIP_STORED)
                            item["audio"] = name
                        else:
                            item["audio"] = ""
                            item["audio_purged"] = True
                    out_lines.append(item)
                    done += 1
                    if progress is not None:
                        progress(done, total)
                uid = package_uid(row)
                meta = {"uid": uid, "id": sid, "started": row["started"], "ended": row["ended"],
                        "title": row["title"], "number": row["number"],
                        "world": row["world"],
                        # 换世界的记录带走，别人的进出（join / leave）不带
                        "visits": [{"ts": e["ts"], "name": e["name"], "count": e["count"]}
                                   for e in store.events(sid) if e["kind"] == "world"]}
                pack.writestr(f"{folder}/session.json", json.dumps(
                    {"session": meta, "people": names, "lines": out_lines},
                    ensure_ascii=False))
                pack.writestr(f"{folder}/transcript.md",
                              render_markdown(row, lines, names, labels))
                entries.append({"dir": f"s{index:03d}", "uid": uid, "title": row["title"],
                                "started": row["started"], "lines": len(lines),
                                "audio": bool(with_audio)})
            pack.writestr("manifest.json", json.dumps(
                {"format": version, "exported_at": time.time(), "sessions": entries},
                ensure_ascii=False))
        os.replace(part, target)
    except BaseException:
        try:
            part.unlink()
        except OSError:
            pass
        raise
    return len(entries)


# ---------------- 导入 ----------------

def _read_limited(pack: zipfile.ZipFile, name: str, limit: int) -> bytes:
    try:
        info = pack.getinfo(name)
    except KeyError as exc:
        raise PackageError(f"包里缺少 {name}") from exc
    if info.file_size > limit:
        raise PackageError(f"{name} 太大")
    with pack.open(info) as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise PackageError(f"{name} 太大")
    return data


def read_manifest(src: str | os.PathLike[str]) -> dict:
    try:
        with zipfile.ZipFile(src) as pack:
            data = json.loads(_read_limited(pack, "manifest.json", MAX_JSON))
    except _UNREADABLE as exc:
        raise PackageError(f"打不开导出包：{exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("sessions"), list):
        raise PackageError("manifest.json 格式不对")
    version = data.get("format")
    if not isinstance(version, int) or not 1 <= version <= FORMAT:
        raise PackageError("这个包来自更新的版本，请先升级")
    return data


def import_package(store: HistoryStore, src: str | os.PathLike[str],
                   progress: Progress | None = None,
                   cancel: Callable[[], bool] | None = None) -> ImportResult:
    """读包、逐场导入。本机已有同一场（同 uid）的跳过；每场一个事务，失败不影响别的场。"""
    manifest = read_manifest(src)
    result = ImportResult()
    entries = manifest["sessions"]
    try:
        pack_file = zipfile.ZipFile(src)
    except (zipfile.BadZipFile, OSError) as exc:
        raise PackageError(f"打不开导出包：{exc}") from exc
    with pack_file as pack:
        for index, entry in enumerate(entries, 1):
            if cancel is not None and cancel():
                result.cancelled = True
                break
            folder = str(entry.get("dir", "")) if isinstance(entry, dict) else ""
            label = str(entry.get("title") or folder) if isinstance(entry, dict) else "?"
            if progress is not None:
                progress(index - 1, len(entries))
            if not _DIR.match(folder):
                result.failed.append((label, "目录名不合法"))
                continue
            try:
                _import_one(store, pack, folder, result, cancel)
            except Cancelled:                    # 正写的这一场已整场回滚
                result.cancelled = True
                break
            except (PackageError, KeyError, *_UNREADABLE) as exc:
                log.warning("导入 %s 失败：%s", folder, exc)
                result.failed.append((label, str(exc)))
        if progress is not None and not result.cancelled:
            progress(len(entries), len(entries))
    return result


def _import_one(store: HistoryStore, pack: zipfile.ZipFile, folder: str,
                result: ImportResult, cancel: Callable[[], bool] | None = None) -> None:
    data = json.loads(_read_limited(pack, f"sessions/{folder}/session.json", MAX_JSON))
    meta = dict(data["session"])
    uid = str(meta.get("uid") or "")
    if not uid:
        raise PackageError("缺少会话标识")
    if store.has_session_uid(uid):
        result.skipped += 1
        return
    people = {str(k): str(v or "") for k, v in dict(data.get("people") or {}).items()}
    lines = []
    for item in data["lines"]:
        item = dict(item)
        name = str(item.get("audio") or "")
        if name:
            base = name.removeprefix("audio/")
            if name != f"audio/{base}" or not (found := _AUDIO.match(base)):
                raise PackageError("录音路径不合法")
            item["suffix"] = found.group(1)
            item["wav"] = _wav_reader(pack, f"sessions/{folder}/{name}", result, cancel)
        lines.append(item)
    sid = store.import_session(meta, lines, people)
    result.imported.append(sid)


def _wav_reader(pack: zipfile.ZipFile, name: str, result: ImportResult,
                cancel: Callable[[], bool] | None = None) -> Callable[[], bytes | None]:
    def read() -> bytes | None:
        if cancel is not None and cancel():
            raise Cancelled
        try:
            data = _read_limited(pack, name, MAX_WAV)
        except PackageError:
            result.bad_audio += 1
            return None
        if not recordings.acceptable(data, Path(name).suffix, MAX_WAV):
            result.bad_audio += 1
            return None
        return data
    return read
