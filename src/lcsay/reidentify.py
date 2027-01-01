"""把一场会话的自动标记抹掉，按已经认定的人重新认一遍。

- 手动标过的句子和分段一律不动。
- 参照物只有「认定过的人」：起过名字的、在声纹库里的、手动标过的。他们这一场里
  自动攒的声纹不算数（它正是可能认错的那部分），除非别无其它样本。
- 默认不新建人，拿不准的一律不标。
- 整个过程可以取消、做完可以撤销：改过什么都记在 `Snapshot` 里。
"""

from __future__ import annotations

import copy
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field

import numpy as np

from .history_store import HistoryStore, pack_vec, unpack_vec
from .speakers import (
    HOW_ROOM,
    HOW_TAG,
    SHOW_LINES,
    STATUS_UNSURE,
    SpeakerBook,
    decode_vec,
    make_part,
    new_below,
    score,
    thresholds,
)
from .voiceprint import STATUS_MULTI, STATUS_SHORT, VoiceModels

_FIELDS = ("person", "how", "status", "score", "vec", "parts")


@dataclass
class Snapshot:
    session: str
    rows: list[dict] = field(default_factory=list)       # 改之前的样子
    detached: list[int] = field(default_factory=list)    # 从本场摘掉的旧「声音 N」
    created: list[int] = field(default_factory=list)     # 这次新建的人


@dataclass
class Report:
    total: int = 0                 # 要认的句子数
    marked: int = 0
    unmarked: int = 0
    new_people: int = 0
    no_reference: bool = False     # 一个认定过的人都没有：什么都没动
    cancelled: bool = False


def _manual(row: dict) -> bool:
    return row["how"] == "manual"


def _keep(row: dict) -> bool:
    """用户指认的、名牌上看到的、房间里没有别人的，都比重新听一遍声音准：不改。"""
    return row["how"] in ("manual", HOW_TAG, HOW_ROOM)


def _references(store: HistoryStore, session: str,
                rows: list[dict]) -> tuple[set[int], dict[int, list[np.ndarray]]]:
    """(认定过的人, 他们可用的声纹)。"""
    marked = {r["person"] for r in rows if _manual(r) and r["person"]}
    marked |= {p["person"] for r in rows for p in r["parts"]
               if p.get("how") == "manual" and p.get("person")}
    prints = store.prints()
    marked |= {p["person"] for p in prints if p["source"] == "manual"}
    known = {p["id"] for p in store.people()
             if p["library"] or p["name"] or p["id"] in marked}
    own: dict[int, list[np.ndarray]] = {}
    other: dict[int, list[np.ndarray]] = {}
    for row in prints:
        vec = unpack_vec(row["vec"])
        if row["person"] not in known or vec is None:
            continue
        suspect = row["source"] == "auto" and row["session"] == session
        (own if suspect else other).setdefault(row["person"], []).append(vec)
    return known, {**own, **other}


def _pick(refs: dict[int, list[np.ndarray]], vec: np.ndarray) -> tuple[int | None, float]:
    """够像且明显胜过第二名才认。返回 (人, 最高分)。"""
    ranked = sorted(((score(v, vec), pid) for pid, v in refs.items()), reverse=True)
    if not ranked:
        return None, -1.0
    best, pid = ranked[0]
    second = ranked[1][0] if len(ranked) > 1 else -1.0
    join, margin = thresholds()
    return (pid if best >= join and best - second >= margin else None), best


def reidentify(store: HistoryStore, models: VoiceModels | None, session: str, *,
               allow_new: bool = False, loose: bool = True,
               lock: AbstractContextManager | None = None,
               transcribe: Callable[[np.ndarray], str] | None = None,
               progress: Callable[[int, int], None] | None = None,
               cancelled: Callable[[], bool] | None = None) -> tuple[Report, Snapshot]:
    lock = lock or threading.Lock()
    rows = [r for r in store.lines(session) if r["channel"] == "speaker"]
    snap = Snapshot(session)
    todo = [r for r in rows if not _keep(r)]
    report = Report(total=len(todo))
    known, refs = _references(store, session, rows)
    if not refs and not allow_new:
        report.no_reference = True
        return report, snap
    book = SpeakerBook(store)
    for index, row in enumerate(todo):
        if cancelled is not None and cancelled():
            undo(store, snap)
            report.cancelled = True
            return report, Snapshot(session)
        if progress is not None:
            progress(index, len(todo))
        snap.rows.append({"id": row["id"], **{k: copy.deepcopy(row[k]) for k in _FIELDS}})
        audio = store.load_audio(row["id"])
        vec, status, seconds = unpack_vec(row["vec"]), row["status"], float(row["seconds"])
        if audio is not None and models is not None:
            with lock:
                found = models.analyse(audio, loose)
            vec, status, seconds = found.vec, found.status, found.seconds
        elif vec is not None and status != STATUS_SHORT:
            status = ""
        parts = copy.deepcopy(row["parts"])
        if (not parts and status == STATUS_MULTI and loose
                and audio is not None and models is not None):
            with lock:
                spans = models.split(audio, loose=loose)
            if any(span.kind == "voice" for span in spans):
                parts = [make_part(span) for span in spans]
                for part in parts:
                    if transcribe is not None and part["kind"] == "voice":
                        part["text"] = transcribe(audio[part["s"]:part["e"]])
        for part in parts:
            if part.get("how") == "manual":
                continue
            part["person"], part["how"] = None, ""
            piece = decode_vec(part.get("vec", "")) if part.get("kind") == "voice" else None
            if piece is not None:
                pid, _best = _pick(refs, piece)
                if pid is not None:
                    part["person"], part["how"] = pid, "auto"
        person, how, best = None, "", None
        if vec is not None and status in ("", STATUS_SHORT):
            person, best = _pick(refs, vec)
            if person is None and allow_new and not status and best < new_below():
                person = store.new_person(session)
                snap.created.append(person)
                refs[person] = [vec]
            if person is not None:
                how, status = "auto", STATUS_SHORT if status == STATUS_SHORT else ""
                if person in snap.created and audio is not None:
                    book.add_print(person, vec, audio, source="auto", session=session,
                                   line=row["id"], seconds=seconds)
                    refs[person] = [unpack_vec(p["vec"]) for p in store.prints(person)]  # type: ignore[misc]
            elif not status:
                status = STATUS_UNSURE
        elif status == STATUS_UNSURE:
            status = ""
        if person is not None:
            store.show_person(person)
        store.update_line(row["id"], person=person, how=how, status=status, score=best,
                          vec=pack_vec(vec), parts=parts)
        if person is not None or any(p.get("person") for p in parts):
            report.marked += 1
        else:
            report.unmarked += 1
    # 只听到一句的新声音不算一个人：和实时识别的规矩一致
    for pid in list(snap.created):
        if store.person_totals(pid)[0] < SHOW_LINES:
            store.delete_person(pid)
            snap.created.remove(pid)
            report.marked -= 1
            report.unmarked += 1
    report.new_people = len(snap.created)
    _detach(store, snap, known)
    if progress is not None:
        progress(len(todo), len(todo))
    return report, snap


def _detach(store: HistoryStore, snap: Snapshot, known: set[int]) -> None:
    """本场里没人指着的旧「声音 N」从本场摘掉：不然之后回头补标又会把他认回来。"""
    used: set[int] = set()
    for row in store.lines(snap.session):
        used.update(i for i in [row["person"], *(p.get("person") for p in row["parts"])] if i)
    for person in store.people():
        if (person["session"] == snap.session and person["id"] not in used
                and person["id"] not in known and person["id"] not in snap.created):
            store.set_person_session(person["id"], "")
            snap.detached.append(person["id"])


def undo(store: HistoryStore, snap: Snapshot) -> None:
    """放回原样。之后又手动标过的句子不动。"""
    for pid in snap.detached:
        store.set_person_session(pid, snap.session)
    for pid in snap.created:
        store.delete_person(pid)
    for row in snap.rows:
        now = store.line(row["id"])
        if now is None or _manual(now):
            continue
        store.update_line(row["id"], **{k: row[k] for k in _FIELDS})
