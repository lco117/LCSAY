"""统计页从会话历史里算出来的几样：活跃时段、说 / 听的语言、常聊的人、常去的世界。

只读，只出数字和名字；导入进来的会话（别人的记录）不算。
"""

from __future__ import annotations

from .history_store import HistoryStore

#: 本机录的会话
_OWN = "s.uid=''"


def script_lang(text: str) -> str:
    """按文字种类粗分语言（识别结果不带语言标记）；认不出返回空串。拉丁字母一律算 en。"""
    if any("぀" <= ch <= "ヿ" for ch in text):
        return "ja"
    if any("가" <= ch <= "힣" for ch in text):
        return "ko"
    if any("Ѐ" <= ch <= "ӿ" for ch in text):
        return "ru"
    if any("一" <= ch <= "鿿" for ch in text):
        return "zh"
    if any(ch.isascii() and ch.isalpha() for ch in text):
        return "en"
    return ""


def collect(store: HistoryStore, top: int = 8) -> dict:
    """可能要扫很多行，放后台线程里调。"""
    hours = [0] * 24
    for row in store._rows(
            "SELECT CAST(strftime('%H', l.ts, 'unixepoch', 'localtime') AS INTEGER) AS h, "
            f"COUNT(*) AS n FROM lines l JOIN sessions s ON s.id=l.session WHERE {_OWN} "
            "GROUP BY 1"):
        hours[row["h"]] = row["n"]

    mine: dict[str, int] = {}
    heard: dict[str, int] = {}
    for row in store._rows(
            "SELECT l.channel, l.src FROM lines l JOIN sessions s ON s.id=l.session "
            f"WHERE {_OWN} AND l.channel IN ('mic','speaker')"):
        code = script_lang(row["src"])
        if code:
            counts = mine if row["channel"] == "mic" else heard
            counts[code] = counts.get(code, 0) + 1

    # 没起名的「声音 N」只在一场里有意义，跨会话排名只算起过名字的
    people = [(row["name"], row["n"]) for row in store._rows(
        "SELECT p.name, COUNT(*) AS n FROM lines l JOIN sessions s ON s.id=l.session "
        f"JOIN people p ON p.id=l.person WHERE {_OWN} AND l.channel<>'mic' AND p.name<>'' "
        "GROUP BY p.name ORDER BY n DESC, p.name LIMIT ?", (top,))]

    return {"hours": hours, "mine": mine, "heard": heard, "people": people,
            "worlds": _worlds(store, top)}


def _worlds(store: HistoryStore, top: int) -> list[tuple[str, int, int]]:
    """(世界名, 在里面的句数, 去过它的会话数)，句数多的在前。"""
    lines: dict[str, int] = {}
    seen: dict[str, set[str]] = {}
    rows = store._rows(
        "SELECT s.id, s.world, (SELECT COUNT(*) FROM lines l WHERE l.session=s.id) AS n "
        f"FROM sessions s WHERE {_OWN}")
    visited = store.world_segments_many([row["id"] for row in rows])
    for row in rows:
        parts = visited.get(row["id"], [])
        if not parts and row["world"]:          # 早先只记了会话名上那一个世界
            parts = [{"world": row["world"], "lines": row["n"]}]
        for part in parts:
            lines[part["world"]] = lines.get(part["world"], 0) + part["lines"]
            seen.setdefault(part["world"], set()).add(row["id"])
    ranked = sorted(lines, key=lambda name: (-lines[name], name))
    return [(name, lines[name], len(seen[name])) for name in ranked if lines[name]][:top]
