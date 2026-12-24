"""打包裁剪表不能把源码要用的 Qt 模块裁掉（1.6.1 因此一启动就崩）。"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _trim():
    spec = importlib.util.spec_from_file_location("qt_trim", ROOT / "packaging" / "qt_trim.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_trim_table_keeps_every_qt_module_the_source_imports():
    used = set()
    for path in (ROOT / "src").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        used.update(re.findall(r"^\s*(?:from|import)\s+(PySide6\.Qt\w+)", text, re.M))
    trim = _trim()
    cut = set(trim.EXCLUDED_MODULES)
    assert not (used & cut), f"源码用到、却被打包裁掉的 Qt 模块：{sorted(used & cut)}"
    for module in used:
        dll = "qt6" + module.split(".")[-1][2:].lower()
        assert not any(dll.startswith(prefix) or prefix.startswith(dll)
                       for prefix in trim._DROPPED_DLLS), f"{module} 的 DLL 被裁掉了"


def test_trim_keeps_the_image_plugins_users_pick_pictures_with():
    """1.7.0 和更早的安装版选 jpg / webp 当背景没有反应：格式插件被裁掉了。"""
    trim = _trim()
    for name in ("qjpeg", "qwebp", "qico"):
        assert trim._wanted(f"PySide6\\plugins\\imageformats\\{name}.dll")
    assert not trim._wanted("PySide6\\plugins\\imageformats\\qtiff.dll")
