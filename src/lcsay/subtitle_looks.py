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


#: 新样式共同的底子：不描边，译文不用说话人的颜色（名字照样有颜色）
_CALM = {"outline": 0, "color_by_speaker": False}

LOOKS = (
    Look("default", "默认", {}),
    Look("ink", "墨", {**_CALM, "bg_color": "#14181e", "bg_opacity": 0.8, "radius": 12,
                      "text_color": "#f3f5f7", "source_color": "#a3afbc"}),
    Look("sea", "深海", {**_CALM, "bg_color": "#10263d", "bg_opacity": 0.86, "radius": 12,
                       "text_color": "#e8f2fb", "source_color": "#8fb0cd"}),
    Look("fog", "雾", {**_CALM, "bg_color": "#2b323a", "bg_opacity": 0.74, "radius": 14,
                      "text_color": "#ffffff", "source_color": "#d3dae1"}),
    Look("sky", "雾蓝", {**_CALM, "bg_color": "#dfe8f1", "bg_opacity": 0.94, "radius": 14,
                       "text_color": "#1f3a5a", "source_color": "#516980"}),
    Look("sakura", "樱", {**_CALM, "bg_color": "#f7e9ea", "bg_opacity": 0.94, "radius": 16,
                         "text_color": "#6b3a46", "source_color": "#835e67"}),
    Look("cinema", "影院", {**_CALM, "background": "clear", "text_color": "#fbf7ec",
                          "source_color": "#e3ded0", "outline": 3, "outline_color": "#1c1a17"}),
)


def current(settings: Any) -> str:
    """现在用的是哪一套；改过其中某一项就都不算，返回空串。"""
    now = {key: getattr(settings, key) for key in LOOK_KEYS}
    return next((look.id for look in LOOKS if look.values == now), "")
