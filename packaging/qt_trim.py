"""两个 PyInstaller spec 共用：从产物里去掉用不到的文件。

界面用 QtCore / QtGui / QtWidgets / QtSvg，单实例还要 QtNetwork（本地管道）。
PyInstaller 的 PySide6 钩子会顺手带上
软件 OpenGL、QML/Quick、PDF、网络、翻译文件和一批插件，加起来几十 MB。
Qt 仍然是**动态链接**的独立 DLL（LGPL-3.0 要求用户可替换），这里只做删减，不做合并。
"""

from __future__ import annotations

import sys

#: 不让分析器去收的模块
EXCLUDED_MODULES = [
    "tkinter", "_tkinter",
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets",
    "PySide6.QtQuickControls2", "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets", "PySide6.QtSql",
    "PySide6.QtTest", "PySide6.QtXml", "PySide6.QtDesigner", "PySide6.QtHelp",
    "PySide6.QtUiTools", "PySide6.QtPrintSupport", "PySide6.QtConcurrent",
    "PySide6.QtSvgWidgets",
]
if sys.platform == "win32":
    EXCLUDED_MODULES.append("PySide6.QtDBus")   # Linux 上截屏要用

#: 要丢的 DLL（文件名前缀，小写）
_DROPPED_DLLS = (
    "opengl32sw", "d3dcompiler_", "qt6qml", "qt6quick", "qt6pdf", "qt6opengl",
    "qt6virtualkeyboard",
)

#: 保留的插件：窗口平台（offscreen 给打包后的冒烟测试用）、系统样式、图标格式，
#: 以及用户会拿来当背景的 jpg / webp（png、bmp 是 QtGui 自带的）
_KEPT_PLUGINS = (
    "plugins/platforms/qwindows.dll",
    "plugins/platforms/qoffscreen.dll",
    "plugins/styles/",
    "plugins/imageformats/qico.dll",
    "plugins/imageformats/qjpeg.dll",
    "plugins/imageformats/qwebp.dll",
) if sys.platform == "win32" else (
    "plugins/platforms/libqxcb.so",
    "plugins/platforms/libqwayland",
    "plugins/xcbglintegrations/libqxcb-glx",   # VR 的画面靠 OpenGL 传
    "plugins/platforms/libqoffscreen.so",
    "plugins/wayland-shell-integration/",
    "plugins/wayland-decoration-client/",
    "plugins/platforminputcontexts/",           # 输入法：没有它，输入框里打不了中文
    "plugins/imageformats/libqico.so",
    "plugins/imageformats/libqjpeg.so",
    "plugins/imageformats/libqwebp.so",
)
#: Linux 上要丢的 Qt 库；QtOpenGL 不能丢，窗口平台插件要用
_DROPPED_QT_LIBS = ("libqt6qml", "libqt6quick", "libqt6pdf", "libqt6virtualkeyboard",
                    "libqt6eglfs")


def _wanted(dest: str) -> bool:
    path = dest.replace("\\", "/").lower()
    path = path.replace("pyside6/qt/", "pyside6/")      # Linux 的轮子多一层 Qt/
    name = path.rsplit("/", 1)[-1]
    # OpenCC 轮子里带的 C++ 开发文件与命令行工具：运行时只要扩展模块和词典
    if "opencc/clib/" in path and (
            "/include/" in path or "/bin/" in path
            or name.endswith((".lib", ".cmake", ".pc"))):
        return False
    # openvr 轮子带着各平台的库，只留这个系统的 64 位那个
    other = (".so", ".dylib") if sys.platform == "win32" else (".dll", ".dylib")
    if "openvr/" in path and ("api_32" in name or name.endswith(other)):
        return False
    # 显卡加速库按需下载（lcsay/gpulib.py）
    if name == "ggml-vulkan.dll":
        return False
    # onnxruntime 的 Python 扩展是自带完整运行时的（导入表不引用它），这个 22 MB 的
    # C API DLL 只给 C/C++ 程序用
    if path.endswith("onnxruntime/capi/onnxruntime.dll") \
            or "onnxruntime/capi/libonnxruntime.so" in path:
        return False
    # Windows 10 起系统自带 UCRT 与 api-ms-win-* 转发库
    if (name == "ucrtbase.dll" or name.startswith("api-ms-win-")) and name.endswith(".dll"):
        return False
    if name.startswith(_DROPPED_DLLS) and name.endswith(".dll"):
        return False
    if name.startswith(_DROPPED_QT_LIBS):
        return False
    if "pyside6/" not in path:
        return True
    if "pyside6/translations/" in path:
        return False
    if "pyside6/plugins/" in path:
        return any(kept in path for kept in _KEPT_PLUGINS)
    return True


def trim(toc):
    """过滤一份 TOC（`a.binaries` / `a.datas`）。"""
    return [entry for entry in toc if _wanted(entry[0])]
