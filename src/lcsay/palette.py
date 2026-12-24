"""深 / 浅两套调色板：与界面框架无关的纯数据。

颜色只在这里定义一次；`ui/theme.py` 在它上面生成样式表。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

#: 有人叫我的那一句用的金色，深浅两套上都看得清
CALLED = "#ffc940"


@dataclass(frozen=True)
class Palette:
    name: str
    label: str
    bg: str            # 窗口底色
    surface: str       # 卡片
    surface_alt: str   # 次级控件（输入框、未选中标签）
    border: str
    text: str
    text_dim: str
    accent: str
    accent_fg: str
    danger: str
    ok: str
    track: str
    hover: str

    def to_dict(self) -> dict:
        return {"name": self.name}


DARK = Palette(
    name="dark", label="深色",
    bg="#0e1318", surface="#161e26", surface_alt="#1d2731", border="#2a3743",
    text="#e7eef5", text_dim="#93a4b5",
    accent="#4da3ff", accent_fg="#08121b",
    danger="#ff6f6f", ok="#4dd4a8",
    track="#1f2a34", hover="#243342",
)

LIGHT = Palette(
    name="light", label="浅色",
    bg="#f2f5f8", surface="#ffffff", surface_alt="#eaeff5", border="#d5dee7",
    text="#18222c", text_dim="#5b6a79",
    accent="#2f7fe0", accent_fg="#ffffff",
    danger="#d64545", ok="#12876a",
    track="#e3e9f0", hover="#dde6ef",
)

PALETTES = {DARK.name: DARK, LIGHT.name: LIGHT}

#: 可选的强调色：(存进设置的值, 名字)。"" = 两套主题自带的蓝
ACCENTS = (
    ("", "蓝色"), ("#a97bff", "紫色"), ("#f06ab2", "粉色"), ("#ff6b6b", "红色"),
    ("#ff9142", "橙色"), ("#e5b93c", "黄色"), ("#4cc77a", "绿色"), ("#2fc1c9", "青色"),
)


def palette_for(name: str | None) -> Palette:
    return PALETTES.get((name or "").strip().lower(), DARK)


def luminance(color: str) -> float:
    """有多亮，0 黑 … 1 白（WCAG 的算法）。"""
    parts = [int(color.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


@lru_cache(maxsize=256)
def readable(color: str, ground: str, least: float = 4.0) -> str:
    """浅色底上看不清的颜色往黑里压，压到和底的对比度够 `least` 为止；本来就看得清的不动。"""
    shade, back = color, luminance(ground) + 0.05
    for step in range(1, 10):
        if back / (luminance(shade) + 0.05) >= least:
            break
        shade = blend(color, "#000000", step / 10)
    return shade


def blend(color: str, other: str, ratio: float) -> str:
    """把两个 #rrggbb 按比例混合；ratio=0 → color，1 → other。"""
    def parts(c: str):
        c = c.lstrip("#")
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))

    a, b = parts(color), parts(other)
    mixed = tuple(round(x + (y - x) * ratio) for x, y in zip(a, b, strict=True))
    return "#{:02x}{:02x}{:02x}".format(*mixed)
