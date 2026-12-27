"""会话历史的分析：谁说了多久、时间线、认人把握、声纹的二维位置与样本质量。

全是不依赖界面的纯函数，传进去的是 `HistoryStore` 取出来的行（字典）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .history_store import unpack_vec

RATE = 16000
#: 自动认人的得分低于它就标「存疑」（认人门槛是 0.50，高于 0.60 才算稳）
SHAKY = 0.60
#: 声纹样本短于它（秒）只能算凑数，质量差
SHORT_PRINT_S = 1.0
#: 样本和本人其余样本的平均相似度低于它，多半是混进了别人 / 噪声
OUTLIER_BELOW = 0.35

ME = ("me", 0)
UNKNOWN = ("unknown", 0)


def _key(person: int | None, shown: dict) -> tuple[str, int]:
    return ("person", person) if person is not None and person in shown else UNKNOWN


def spans(line: dict, shown: dict) -> list[tuple[tuple[str, int], float, float]]:
    """这一句里每个人说的片段：`(谁, 离本句开头多少秒, 多少秒)`。

    整句认了人就是一段；没认整句、但切出的段标了人，就按段算。
    """
    seconds = float(line.get("seconds") or 0.0)
    if line["channel"] == "mic":
        return [(ME, 0.0, seconds)]
    if line["channel"] != "speaker":
        return []                               # 屏幕文字之类没有说话人
    if line.get("person") in shown:
        return [(_key(line["person"], shown), 0.0, seconds)]
    voices = [p for p in line.get("parts") or [] if p.get("kind") == "voice"]
    if not voices:
        return [(UNKNOWN, 0.0, seconds)]
    return [(_key(p.get("person"), shown), float(p.get("s") or 0) / RATE,
             max(0.0, float(p.get("e") or 0) - float(p.get("s") or 0)) / RATE)
            for p in voices]


@dataclass
class Share:
    key: tuple[str, int]
    seconds: float = 0.0
    lines: int = 0
    fraction: float = 0.0


def talk_shares(lines: list[dict], shown: dict) -> list[Share]:
    """每个人说了多久、几句，按时长从多到少；`fraction` 是占全部说话时长的比例。"""
    table: dict[tuple[str, int], Share] = {}
    seen: set[tuple[tuple[str, int], int]] = set()
    for line in lines:
        for key, _offset, length in spans(line, shown):
            share = table.setdefault(key, Share(key))
            share.seconds += length
            if (key, line["id"]) not in seen:
                seen.add((key, line["id"]))
                share.lines += 1
    total = sum(s.seconds for s in table.values())
    for share in table.values():
        share.fraction = share.seconds / total if total > 0 else 0.0
    return sorted(table.values(), key=lambda s: (-s.seconds, s.key))


@dataclass
class Block:
    key: tuple[str, int]
    start: float            # 离本场第一句多少秒
    length: float
    line: int


def timeline(lines: list[dict], shown: dict) -> tuple[list[Block], float]:
    """时间线上的块（每个片段一块）和整场的总长（秒）。"""
    if not lines:
        return [], 0.0
    origin = min(float(x["ts"]) for x in lines)
    blocks: list[Block] = []
    end = 0.0
    for line in lines:
        base = float(line["ts"]) - origin
        for key, offset, length in spans(line, shown):
            # 太短的画不出来，给个最小宽度，免得一句话在图上消失
            blocks.append(Block(key, base + offset, max(length, 0.2), line["id"]))
            end = max(end, base + offset + max(length, 0.2))
    return blocks, end


def overlaps(blocks: list[Block]) -> float:
    """不同人同时在说的总时长（秒）：抢话、插话的程度。"""
    events = sorted([(b.start, 1, b.key) for b in blocks]
                    + [(b.start + b.length, -1, b.key) for b in blocks])
    active: dict[tuple[str, int], int] = {}
    total, last = 0.0, 0.0
    for at, kind, key in events:
        if len([k for k, n in active.items() if n > 0]) > 1:
            total += at - last
        last = at
        active[key] = active.get(key, 0) + kind
    return total


# ---------- 认人把握 ----------
def confidence(line: dict) -> str:
    """"manual"（手动标的）| "sure" | "shaky"（存疑）| ""（没有可说的，比如我自己）。"""
    if line["channel"] != "speaker":
        return ""
    if line.get("how") == "manual":
        return "manual"
    if line.get("how") in ("tag", "room"):      # 看名牌认出来的、房间里没有别人的
        return "sure"
    if line.get("status") == "unsure":
        return "shaky"
    if line.get("person") is None:
        return ""
    score = line.get("score")
    if score is None:
        return ""
    return "sure" if float(score) >= SHAKY else "shaky"


# ---------- 声纹 ----------
def project_2d(vectors: np.ndarray) -> np.ndarray:
    """把一堆声纹压成平面上的点（主成分分析）。点少于 3 个时排成一条线 / 一个点。"""
    data = np.asarray(vectors, dtype=np.float64)
    if data.ndim != 2 or not len(data):
        return np.zeros((0, 2))
    centered = data - data.mean(axis=0)
    if len(data) < 3 or not np.any(centered):
        out = np.zeros((len(data), 2))
        out[:, 0] = np.arange(len(data)) - (len(data) - 1) / 2.0
        return out
    _u, _s, vt = np.linalg.svd(centered, full_matrices=False)
    out = centered @ vt[:2].T
    if out.shape[1] < 2:
        out = np.hstack([out, np.zeros((len(out), 1))])
    return out


@dataclass
class PrintInfo:
    id: int
    person: int
    seconds: float
    source: str
    audio: str
    similarity: float        # 和本人其余样本的平均相似度（只有一条时是 1）
    flags: list[str] = field(default_factory=list)   # short | outlier


@dataclass
class Voice:
    person: int
    vectors: np.ndarray
    centroid: np.ndarray
    prints: list[PrintInfo]


def voices(prints: list[dict]) -> dict[int, Voice]:
    """按人归拢声纹样本，并给每条样本算质量。"""
    grouped: dict[int, list[tuple[dict, np.ndarray]]] = {}
    for row in prints:
        vec = unpack_vec(row["vec"])
        if vec is not None:
            grouped.setdefault(row["person"], []).append((row, vec.astype(np.float64)))
    out: dict[int, Voice] = {}
    for person, items in grouped.items():
        matrix = np.stack([v for _r, v in items])
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        matrix = matrix / np.where(norms == 0, 1.0, norms)
        infos: list[PrintInfo] = []
        for i, (row, _v) in enumerate(items):
            others = np.delete(matrix, i, axis=0)
            similarity = float((others @ matrix[i]).mean()) if len(others) else 1.0
            flags = []
            if 0 < float(row["seconds"] or 0) < SHORT_PRINT_S:
                flags.append("short")
            if len(others) >= 2 and similarity < OUTLIER_BELOW:
                flags.append("outlier")
            infos.append(PrintInfo(row["id"], person, float(row["seconds"] or 0),
                                   row["source"], row["audio"], similarity, flags))
        centroid = matrix.mean(axis=0)
        n = np.linalg.norm(centroid)
        out[person] = Voice(person, matrix, centroid / n if n else centroid, infos)
    return out


def nearest(voice_map: dict[int, Voice], person: int) -> tuple[int, float] | None:
    """和这个人音色最像的另一个人，及相似度；没有别人时 None。"""
    me = voice_map.get(person)
    if me is None:
        return None
    best: tuple[int, float] | None = None
    for other, voice in voice_map.items():
        if other == person:
            continue
        similarity = float(me.centroid @ voice.centroid)
        if best is None or similarity > best[1]:
            best = (other, similarity)
    return best
