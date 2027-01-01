"""场景：把一套设置起个名字存下来，换聊天对象时整套切换。只管数据，不碰界面。

一个场景是 `{"id", "name", "values"}`，`values` 只含 `SCENE_KEYS` 里的字段。以后往
`SCENE_KEYS` 加新字段时，老场景里没有它：不套用，也不算「已改动」。
"""

from __future__ import annotations

import copy
import uuid
from typing import Any

from . import board

#: 跟着场景走的设置，按界面上的说法分组。其余的（设备、密钥、热键、外观……）所有场景共用
GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("语言", ("source_lang", "target_lang", "second_lang_enabled", "second_target_lang",
              "speaker_source_lang", "speaker_target_lang")),
    ("译文格式", ("translate_enabled", "show_source", "source_first", "output_style")),
    ("气泡", ("osc_enabled", "osc_translation", "osc_board")),
    ("气泡看板", ("board_enabled", "board_current")),
    ("朗读", ("tts_enabled", "tts_engine", "tts_voice", "tts_edge_voice", "tts_fish_ref",
              "tts_fish_model", "tts_deepseek_voice", "tts_ali_model", "tts_ali_voice",
              "tts_ja_voice", "tts_zh_voice",
              "tts_rate", "tts_volume", "tts_target_lang",
              "tts_learning_mode", "tts_to_others", "tts_monitor",
              "tts_passthrough", "mic_passthrough_always")),
    # 扬声器通道记的是「用户要不要它开着」：speaker_enabled 是运行状态，启动时总是先关着
    ("扬声器通道", ("speaker_resume",)),
    ("注音", ("pinyin_enabled", "speaker_pinyin_enabled", "ja_bubble_enabled",
              "ja_speaker_enabled", "ja_source_enabled", "ja_bubble_source_enabled",
              "pinyin_source_enabled", "speaker_pinyin_source_enabled", "ja_reading",
              "annotate_inline")),
    ("规则", ("rules_enabled", "rules")),
    ("剪贴板", ("clipboard_enabled", "clipboard_mode", "clipboard_auto_paste",
                "clipboard_paste_when", "clipboard_paste_delay_ms", "dictation_paste")),
)
SCENE_KEYS: tuple[str, ...] = tuple(key for _label, keys in GROUPS for key in keys)

LIMIT = 20
NAME_MAX = 20


def clean(items: object) -> list[dict]:
    """存档里读出来的列表：缺 id、缺名字、重复的丢掉，不认识的字段去掉。"""
    found: list[dict] = []
    seen: set[str] = set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("values"), dict):
            continue
        ident = str(item.get("id") or "")
        name = str(item.get("name") or "").strip()[:NAME_MAX]
        if not ident or not name or ident in seen:
            continue
        seen.add(ident)
        values = {key: item["values"][key] for key in SCENE_KEYS if key in item["values"]}
        found.append({"id": ident, "name": name, "values": values})
    return found[:LIMIT]


def capture(settings: Any) -> dict[str, Any]:
    return {key: copy.deepcopy(getattr(settings, key)) for key in SCENE_KEYS}


def create(name: str, settings: Any) -> dict:
    return {"id": uuid.uuid4().hex[:12], "name": name.strip()[:NAME_MAX],
            "values": capture(settings)}


def find(items: list[dict], ident: str) -> dict | None:
    return next((item for item in items if item["id"] == ident), None)


def taken(items: list[dict], name: str, ident: str = "") -> bool:
    """别的场景已经叫这个名字了（不分大小写）。"""
    key = name.strip().casefold()
    return any(item["id"] != ident and item["name"].casefold() == key for item in items)


def usable(scene: dict, settings: Any) -> dict[str, Any]:
    """现在还套得上的值：场景里记的那套看板已经删了，就不动当前选的。"""
    values = dict(scene["values"])
    wanted = values.get("board_current")
    if wanted is not None and board.find(settings.boards, str(wanted)) is None:
        del values["board_current"]
    return values


def differing(scene: dict, settings: Any) -> list[str]:
    """场景里存的和现在不一样的字段。"""
    return [key for key, value in usable(scene, settings).items()
            if getattr(settings, key) != value]


def group_labels(keys: list[str]) -> list[str]:
    """这些字段属于哪几组（中文原文，按 `GROUPS` 的顺序）。"""
    return [label for label, members in GROUPS if any(key in members for key in keys)]
