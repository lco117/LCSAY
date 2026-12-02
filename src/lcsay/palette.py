"""深 / 浅两套调色板：与界面框架无关的纯数据。

Tk 版（`theme.py`）和 Qt 版（`ui/theme.py`）共用这一份，颜色只在这里定义一次。
"""

from __future__ import annotations

from dataclasses import dataclass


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


def palette_for(name: str | None) -> Palette:
    return PALETTES.get((name or "").strip().lower(), DARK)


def blend(color: str, other: str, ratio: float) -> str:
    """把两个 #rrggbb 按比例混合；ratio=0 → color，1 → other。"""
    def parts(c: str):
        c = c.lstrip("#")
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))

    a, b = parts(color), parts(other)
    mixed = tuple(round(x + (y - x) * ratio) for x, y in zip(a, b, strict=True))
    return "#{:02x}{:02x}{:02x}".format(*mixed)
