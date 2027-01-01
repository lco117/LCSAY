# -*- mode: python ; coding: utf-8 -*-
r"""PyInstaller 打包配置（Windows，**单文件**）。

和 `lcsay.spec` 的唯一区别：这里不带 COLLECT，所有东西塞进一个 exe。
多出来的产物叫 Portable（便携单文件），是给"不想解压、只想双击"的人用的。

代价（也写在 lcsay.spec 的注释里）：
- 冷启动多 3~5 秒 —— onefile 每次运行都要把一百多 MB 解压到 %TEMP%/_MEIxxxx
- 杀软对自解压行为更敏感，比单目录版更容易被误报
- 模型仍然在包外（811 MB，首次运行下载），所以"单文件"只覆盖程序本体

资源定位已经兼容：`paths.py` 里 `resource_root()` 优先看 `sys._MEIPASS`。
"""

import sys

sys.path.insert(0, f"{SPECPATH}/packaging")
import contents
from qt_trim import trim

a = Analysis(
    ["packaging/launcher.py"],
    pathex=["src"],
    binaries=contents.binaries,
    datas=contents.datas,
    hiddenimports=contents.hiddenimports,
    hookspath=[],
    # 先挂启动画面，再让 PySide6 的钩子去装载 Qt
    runtime_hooks=["packaging/rthook_splash.py"],
    excludes=contents.excludes,
    noarchive=False,
)
a.binaries = trim(a.binaries)
a.datas = trim(a.datas)
pyz = PYZ(a.pure)

# 关键差别：exclude_binaries=False + 把 binaries/datas 一起交给 EXE，
# 并且不接 COLLECT —— 这样只产出 dist/Portable/LCSAY.exe 一个文件。
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    exclude_binaries=False,
    name="LCSAY",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    console=False,
    disable_windowed_traceback=False,
    icon="assets/lcsay.ico",
)
