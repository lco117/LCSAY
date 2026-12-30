# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（Linux，单目录）。外面再套一层 AppImage，见 scripts/build_appimage.sh。"""

import sys

sys.path.insert(0, f"{SPECPATH}/packaging")
import contents
from linux_libs import extra_binaries, without_system_libs
from qt_trim import trim

a = Analysis(
    ["packaging/launcher.py"],
    pathex=["src"],
    binaries=contents.binaries + extra_binaries(),
    datas=contents.datas,
    hiddenimports=contents.hiddenimports,
    hookspath=[],
    runtime_hooks=["packaging/rthook_linux.py"],
    excludes=contents.excludes,
    noarchive=False,
)
a.binaries = without_system_libs(trim(a.binaries))
a.datas = trim(a.datas)
pyz = PYZ(a.pure)

exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="LCSAY", debug=False,
          bootloader_ignore_signals=False, strip=False, upx=False, console=True)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="LCSAY")
