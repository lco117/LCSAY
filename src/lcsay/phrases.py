"""常用语：常说的几句存下来，点一下就翻译发出去。纯函数，列表存在设置里。"""

from __future__ import annotations

LIMIT = 9                    # 对应 Alt+1 … Alt+9
MAX_CHARS = 500


def clean(items: object) -> list[str]:
    """读设置：去空、去重、截到上限；写坏了的项目直接丢。"""
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for item in items:
        text = item.strip()[:MAX_CHARS] if isinstance(item, str) else ""
        if text and text not in out:
            out.append(text)
    return out[:LIMIT]


def add(items: object, text: str) -> tuple[list[str], bool]:
    """返回 (新列表, 有没有存进去)。满了或已经有了就原样返回。"""
    current = clean(items)
    text = text.strip()[:MAX_CHARS]
    if not text or text in current or len(current) >= LIMIT:
        return current, False
    return [*current, text], True


def remove(items: object, text: str) -> list[str]:
    return [item for item in clean(items) if item != text]
