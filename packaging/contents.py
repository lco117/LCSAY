"""安装版和单文件版共用的打包清单：带哪些数据文件、原生库和静态分析看不见的模块。

两份 spec 以前各写一遍，单文件版因此漏过测速用的语音，点「测速」就报错。加文件只改这里。
数据文件写相对仓库根目录的路径（spec 就在那里）。
"""

from __future__ import annotations

import sys
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)
from qt_trim import EXCLUDED_MODULES

#: 本机小模型朗读的库：不进仓库，由 scripts/build_tts_native.ps1 现编
TTS_DLL = Path(__file__).resolve().parents[1] / "src/lcsay/assets/chibi_tts_ffi.dll"
if sys.platform == "win32" and not TTS_DLL.is_file():
    raise SystemExit("缺 chibi_tts_ffi.dll：先跑 scripts/build_tts_native.ps1")

datas = []
binaries = [(str(TTS_DLL), "lcsay/assets")] if sys.platform == "win32" else []
hiddenimports = []

# transcribe.cpp：Python 绑定 + ggml 原生库（vulkan 库在 trim 里去掉，按需下载）；
# sounddevice：PortAudio 的 DLL 在 _sounddevice_data/ 里
for pkg in ("transcribe_cpp", "transcribe_cpp_native", "sounddevice", "opencc", "pypinyin"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

# onnxruntime：原生 provider 库
binaries += collect_dynamic_libs("onnxruntime")
datas += collect_data_files("onnxruntime")

# openvr：只要绑定本身和它带的 openvr_api DLL（示例渲染模块依赖 PyOpenGL，不收）
binaries += collect_dynamic_libs("openvr")

hiddenimports += [
    # 按需下载的日语词典（janome）在运行时导入，它用到的标准库要先收进来
    "csv", "gzip", "pickle", "pkgutil", "unicodedata", "zlib",
    # 朗读用的 WinRT 绑定：函数里才导入，静态分析看不全
    "edge_tts",
    "miniaudio",
    "_miniaudio",
    # 录音压缩：函数里才导入；libsndfile 由 PyInstaller 自带的钩子收
    "soundfile",
    "_soundfile",
    "_cffi_backend",
    "winrt.system",
    "winrt.windows.foundation",
    "winrt.windows.foundation.collections",
    "winrt.windows.media.control",
    "winrt.windows.media.speechsynthesis",
    "winrt.windows.storage.streams",
    "openvr",
    "openvr.error_code",
    "pythonosc",
    "pythonosc.udp_client",
    "pythonosc.dispatcher",
    "pythonosc.osc_server",
    "httpx",
    "h11",
    "httpcore",
    "anyio",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtSvg",
]

# OSCQuery 的 mDNS：zeroconf 的子模块是编译过的扩展，静态分析看不全
hiddenimports += [*collect_submodules("zeroconf"), "ifaddr"]

# 内置资源（Silero VAD v4）
datas += [("src/lcsay/assets/silero_vad_v4.onnx", "lcsay/assets"),
          ("src/lcsay/assets/zh_words.txt", "lcsay/assets"),
          # 识别后端测速用的一小段合成语音
          ("src/lcsay/assets/bench_zh.wav", "lcsay/assets"),
          # 界面语言包（i18n 运行时按 JSON 读取）
          ("src/lcsay/locales", "lcsay/locales"),
          # 托盘图标
          ("assets/lcsay.ico", "lcsay/assets"),
          # 顶栏/任务栏图标
          ("assets/lcsay.png", "lcsay/assets"),
          # 「项目主页」按钮上的 GitHub 猫（白描边 + 透明底）
          ("assets/github.png", "lcsay/assets"),
          ("assets/github-dark.png", "lcsay/assets"),
          # Qt 的许可证全文（LGPL-3.0 引用了 GPL-3.0，两份一起带）与第三方声明
          ("licenses", "licenses"),
          # 本项目自己的许可证（AGPL-3.0），单文件版里没有别的地方放
          ("LICENSE", "licenses"),
          ("THIRD_PARTY_NOTICES.md", "licenses"),
          # 开启 OSC 的图文教程（三张实机截图）
          ("src/lcsay/assets/osc", "lcsay/assets/osc"),
          # SteamVR 手柄动作清单与默认绑定
          ("src/lcsay/assets/vr", "lcsay/assets/vr")]

#: 开发环境里装着、会被依赖链顺手带进来，程序用不到的
excludes = [
    "pytest", "_pytest", "PIL", "matplotlib", "scipy", "pandas",
    "IPython", "pydoc", "doctest", "setuptools", "pip",
    # 开发工具：装在同一个环境里时会被依赖链顺手带进来
    "mypy", "mypyc", "ast_serialize", "librt", "ruff",
    # 只在签名机 / CI 上用，客户端验签靠纯 Python 的 mldsa
    "cryptography",
    # 只是别的包的可选依赖（开发环境里装着），程序用不到
    "pygments", "rich", "openai", "pydantic",
    *EXCLUDED_MODULES,
]
