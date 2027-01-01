"""打包清单和裁剪表：源码要用的 Qt 模块、数据文件一样都不能少（1.6.1 因此一启动就崩）。"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _trim():
    spec = importlib.util.spec_from_file_location("qt_trim", ROOT / "packaging" / "qt_trim.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_trim_table_keeps_every_qt_module_the_source_imports():
    used = set()
    for path in (ROOT / "src").rglob("*.py"):
        if sys.platform == "win32" and path.parent.name == "linux":
            continue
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
    shape = ("PySide6\\plugins\\imageformats\\{}.dll" if sys.platform == "win32"
             else "PySide6/Qt/plugins/imageformats/lib{}.so")
    for name in ("qjpeg", "qwebp", "qico"):
        assert trim._wanted(shape.format(name))
    assert not trim._wanted(shape.format("qtiff"))


@pytest.mark.skipif(sys.platform == "win32", reason="Linux 包的裁剪表")
def test_linux_trim_keeps_what_the_window_and_input_method_need():
    trim = _trim()
    qt = "PySide6/Qt/"
    for kept in ("plugins/platforms/libqxcb.so", "plugins/platforms/libqwayland.so",
                 "plugins/platforms/libqoffscreen.so",
                 "plugins/xcbglintegrations/libqxcb-glx-integration.so",
                 "plugins/platforminputcontexts/libibusplatforminputcontextplugin.so",
                 "plugins/wayland-shell-integration/libxdg-shell.so",
                 "lib/libQt6OpenGL.so.6", "lib/libQt6DBus.so.6", "lib/libQt6XcbQpa.so.6"):
        assert trim._wanted(qt + kept), kept
    for cut in ("plugins/platformthemes/libqgtk3.so", "lib/libQt6Quick.so.6"):
        assert not trim._wanted(qt + cut), cut


def test_both_builds_share_one_list_and_it_covers_every_asset():
    """单文件版以前自己写一份清单，漏了测速用的语音。"""
    for name in ("lcsay.spec", "lcsay-portable.spec", "lcsay-linux.spec"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "datas=contents.datas" in text and "hiddenimports=contents.hiddenimports" in text
        assert "excludes=contents.excludes" in text
    listed = set(re.findall(r'\("((?:src/lcsay|assets)/[^"]+)", "',
                            (ROOT / "packaging" / "contents.py").read_text(encoding="utf-8")))
    for path in (ROOT / "src" / "lcsay" / "assets").iterdir():
        if path.name != "__pycache__":
            assert path.relative_to(ROOT).as_posix() in listed, f"{path.name} 没有打进安装包"
    for source in listed:
        assert (ROOT / source).exists(), source
