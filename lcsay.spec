# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（Windows，单目录）。

为什么要单目录（不是 onefile）：onnxruntime 与 transcribe.cpp 的原生库加起来
一两百 MB，onefile 每次启动都要解压到临时目录，冷启动多 3~5 秒；模型还在外面。
单目录展开即用，NSIS/zip 两种发布方式都简单。

模型不打包（811 MB），首次运行下载；只有 1.7 MB 的 Silero VAD 内置。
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

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="LCSAY",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # 窗口程序；命令行用法靠 AttachConsole 抢回控制台
    disable_windowed_traceback=False,
    icon="assets/lcsay.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="LCSAY",
)
