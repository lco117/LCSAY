"""界面字体：私有注册随包的 Noto Sans SC（SIL OFL 1.1），失败就回退系统字体。

为什么要随包 + 私有注册：

- 用户机器上的字体不可控。英文版 / 精简版 Windows 没有微软雅黑，日文版没有
  等线，用 `Segoe UI` 时中文只能靠系统回退 —— 同一句里中英字形出自两套字体，
  字重和基线都不一致，这是界面"看着难看"的根因。
- Noto Sans SC 一套覆盖中日韩 + 拉丁，界面 7 种语言、翻译 8 种语言都能用同一套
  字形，不会出现"中文雅黑 + 日文游黑"的拼接感。
- 用 `AddFontResourceExW(FR_PRIVATE)` 只在当前进程注册：不写注册表、不需要管理员、
  不打扰系统里其他程序，卸载即干净。

拿不到字体文件时（比如源码运行且 assets 缺失）返回系统回退字体，界面照常起来。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger("fonts")

BUNDLED_DIR = "fonts"
BUNDLED_FILES = ("NotoSansSC-Regular.otf", "NotoSansSC-Medium.otf")
FAMILY = "Noto Sans SC"
# 回退链：优先 Windows 自带、覆盖中日韩的 UI 字体
FALLBACKS = ("Microsoft YaHei UI", "Microsoft YaHei", "Yu Gothic UI",
             "Meiryo UI", "Malgun Gothic", "Segoe UI")

_FR_PRIVATE = 0x10
_FR_NOT_ENUM = 0x20
_resolved: str | None = None
_registered: list[Path] = []


def bundled_path(name: str) -> Path:
    """资源可能在 PyInstaller 的 _MEIPASS / _internal，交给 paths.asset_path 解析。"""
    from .paths import asset_path

    return asset_path(f"{BUNDLED_DIR}/{name}")


def _register(path: Path) -> bool:
    if os.name != "nt" or not path.is_file():
        return False
    try:
        import ctypes

        added = ctypes.windll.gdi32.AddFontResourceExW(
            str(path), _FR_PRIVATE | _FR_NOT_ENUM, 0)
    except Exception as exc:                    # noqa: BLE001
        log.info("注册字体失败 %s：%s", path.name, exc)
        return False
    if added:
        _registered.append(path)
        log.info("已私有注册字体：%s", path.name)
    return bool(added)


def resolve() -> str:
    """返回界面应使用的字体族名；进程内只解析一次。"""
    global _resolved
    if _resolved is not None:
        return _resolved
    ok = all(_register(bundled_path(name)) for name in BUNDLED_FILES)
    if ok:
        _resolved = FAMILY
    else:
        _resolved = FALLBACKS[0]
        log.info("随包字体不可用，回退到 %s", _resolved)
    return _resolved


def describe() -> str:
    """一行说明当前用的是随包字体还是回退字体（写进日志，方便排查）。"""
    family = resolve()
    source = "bundled" if family == FAMILY else "fallback"
    files = ",".join(path.name for path in _registered) or "-"
    return f"{family} ({source}; {files})"


def unregister() -> None:
    """进程退出时撤销私有注册（多实例运行时不至于把字体表越堆越大）。"""
    if os.name != "nt":
        return
    try:
        import ctypes

        for path in _registered:
            ctypes.windll.gdi32.RemoveFontResourceExW(
                str(path), _FR_PRIVATE | _FR_NOT_ENUM, 0)
    except Exception:                           # noqa: BLE001
        pass
    _registered.clear()
