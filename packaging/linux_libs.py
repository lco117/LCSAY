"""Linux 包里带哪些系统库。

PyInstaller 会把依赖到的系统库全收进来。有的必须用用户机器上那份：显卡驱动、声音插件是系统的，
它们要的 libstdc++、libdbus 这些得是同一代，混进我们的旧版就会加载失败。
其余的（xcb 的几个小库、PortAudio）发行版不一定装着，自己带。
"""

from __future__ import annotations

import subprocess

#: 不带，用系统的（文件名前缀）
SYSTEM_LIBS = (
    "libstdc++.so", "libgcc_s.so", "libmvec.so",
    "libGL.so", "libEGL.so", "libGLX.so", "libGLdispatch.so", "libOpenGL.so", "libGLESv2.so",
    "libdrm.so", "libgbm.so", "libvulkan.so",
    "libX11.so", "libX11-xcb.so", "libxcb.so", "libXau.so", "libXdmcp.so",
    "libasound.so", "libpulse", "libpipewire",
    "libfontconfig.so", "libfreetype.so", "libharfbuzz.so",
    "libdbus-1.so", "libsystemd.so", "libudev.so", "libcap.so",
    "libglib-2.0.so", "libgobject-2.0.so", "libgio-2.0.so", "libgmodule-2.0.so",
    "libgthread-2.0.so", "libz.so", "libexpat.so", "libwayland-",
    # 上面这些自己要用的
    "libmount.so", "libblkid.so", "libselinux.so", "libpcre2-8.so", "libgraphite2.so",
    "libxml2.so", "libpng16.so", "libbrotli",
)
#: 程序运行时按名字打开的库，PyInstaller 自己看不出来
LOADED_BY_NAME = ("libportaudio.so.2", "libxcb-xtest.so.0", "libxcb-xinput.so.0")


def extra_binaries() -> list[tuple[str, str]]:
    listing = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True,
                             check=True).stdout
    found = {}
    for line in listing.splitlines():
        name, _arrow, path = line.strip().partition(" => ")
        if path and "x86-64" in name:
            found.setdefault(name.split(" ", 1)[0], path)
    missing = [name for name in LOADED_BY_NAME if name not in found]
    if missing:
        raise SystemExit(f"系统里缺 {'、'.join(missing)}：装法见 docs/LINUX.md")
    return [(found[name], ".") for name in LOADED_BY_NAME]


def without_system_libs(toc):
    return [entry for entry in toc
            if not entry[0].rsplit("/", 1)[-1].startswith(SYSTEM_LIBS)]
