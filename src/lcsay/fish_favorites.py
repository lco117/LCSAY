"""收藏的 Fish 声线：`settings.tts_fish_favorites` 里存 `{"ref": 32 位 ID, "name": 显示名}`。

这里只有纯函数（进出都是新列表），界面在 `ui/widgets/fish_favorites.py`。
"""

from __future__ import annotations

import re

LIMIT = 50
NAME_MAX = 40

_REF = re.compile(r"[0-9a-fA-F]{32}")


def ref_of(value: str) -> str:
    """从 ID 或整条 fish.audio 链接里取声线 ID；认不出返回空串（空 = 默认声线，不能收藏）。"""
    found = _REF.search(value or "")
    return found.group(0).lower() if found else ""


def default_name(ref: str) -> str:
    return ref[:8]


def clean(items: object) -> list[dict]:
    """存档里来的东西不可信：只留认得出 ID 的、去重、限量。"""
    out: list[dict] = []
    seen: set[str] = set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        ref = ref_of(str(item.get("ref") or ""))
        if not ref or ref in seen:
            continue
        seen.add(ref)
        name = " ".join(str(item.get("name") or "").split())[:NAME_MAX]
        out.append({"ref": ref, "name": name or default_name(ref)})
        if len(out) >= LIMIT:
            break
    return out


def index_of(items: list[dict], value: str) -> int:
    ref = ref_of(value)
    return next((i for i, item in enumerate(items) if ref and item["ref"] == ref), -1)


def add(items: list[dict], value: str, name: str = "") -> list[dict]:
    ref = ref_of(value)
    if not ref or index_of(items, ref) >= 0:
        return list(items)
    return clean([*items, {"ref": ref, "name": name}])


def remove(items: list[dict], value: str) -> list[dict]:
    ref = ref_of(value)
    return [item for item in items if item["ref"] != ref]


def rename(items: list[dict], value: str, name: str) -> list[dict]:
    ref = ref_of(value)
    return clean([{**item, "name": name} if item["ref"] == ref else item for item in items])
