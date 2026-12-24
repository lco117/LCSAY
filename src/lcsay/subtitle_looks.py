"""屏幕字幕的现成样式：点一下换整套颜色、描边和背景。

只管颜色这一块。字号、字体、位置、显示几句这些每个人按自己的屏幕调过，换样式时不动。
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any

from .settings import Settings

_FIELDS = ("background", "bg_color", "bg_opacity", "radius", "text_color", "source_color",
           "outline_color", "outline", "color_by_speaker")
#: 换样式时会改的设置
LOOK_KEYS = tuple(f"subtitle_{name}" for name in _FIELDS)
_DEFAULTS = {f.name: f.default for f in fields(Settings) if f.name in LOOK_KEYS}


@dataclass(frozen=True)
class Look:
    id: str
    label: str
    changes: dict[str, Any]                 # 和默认不一样的那几项，键不带前缀

    @property
    def values(self) -> dict[str, Any]:
        return {**_DEFAULTS, **{f"subtitle_{k}": v for k, v in self.changes.items()}}


LOOKS = (
    Look("default", "默认", {}),
    Look("film", "白字黑边", {"background": "clear", "color_by_speaker": False,
                          "source_color": "#f0f0f0"}),
    Look("yellow", "黄字黑边", {"background": "clear", "color_by_speaker": False,
                            "text_color": "#ffe14d", "source_color": "#ffffff"}),
    Look("paper", "白底黑字", {"bg_color": "#ffffff", "bg_opacity": 0.92, "radius": 14,
                           "text_color": "#1b2430", "source_color": "#5d6978", "outline": 0,
                           "color_by_speaker": False}),
    Look("neon", "霓虹", {"background": "clear", "text_color": "#8ff6ff",
                        "source_color": "#e4dcff", "outline_color": "#3a1d8a", "outline": 6,
                        "color_by_speaker": False}),
    Look("pink", "粉色", {"bg_color": "#ffe3ee", "bg_opacity": 0.92, "radius": 22,
                        "text_color": "#a8345f", "source_color": "#a06a80", "outline": 0,
                        "color_by_speaker": False}),
    Look("contrast", "高对比", {"bg_color": "#000000", "bg_opacity": 1.0, "radius": 4,
                             "text_color": "#ffff00", "source_color": "#ffffff", "outline": 0,
                             "color_by_speaker": False}),
)


def current(settings: Any) -> str:
    """现在用的是哪一套；改过其中某一项就都不算，返回空串。"""
    now = {key: getattr(settings, key) for key in LOOK_KEYS}
    return next((look.id for look in LOOKS if look.values == now), "")
