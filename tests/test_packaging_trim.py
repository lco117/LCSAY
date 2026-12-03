"""打包过滤规则：删掉的文件确实用不到，留下的不能误删。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packaging"))

from qt_trim import trim


def _kept(*names: str) -> list[str]:
    return [entry[0] for entry in trim([(name, "src", "BINARY") for name in names])]


def test_drops_unused_runtime_files():
    assert _kept("onnxruntime\\capi\\onnxruntime.dll", "ucrtbase.dll",
                 "api-ms-win-crt-math-l1-1-0.dll", "PySide6/opengl32sw.dll",
                 "transcribe_cpp_native\\_native\\ggml-vulkan.dll") == []


def test_drops_opencc_development_files():
    assert _kept("opencc/clib/lib/opencc.lib", "opencc\\clib\\bin\\opencc.exe",
                 "opencc/clib/include/opencc/opencc.h",
                 "opencc/clib/lib/pkgconfig/opencc.pc") == []
    names = ("opencc/clib/share/opencc/s2twp.json", "opencc/clib/opencc_clib.cp313-win_amd64.pyd")
    assert _kept(*names) == list(names)


def test_keeps_what_the_app_needs():
    names = ("onnxruntime\\capi\\onnxruntime_pybind11_state.pyd",
             "onnxruntime/capi/onnxruntime_providers_shared.dll",
             "PySide6/Qt6Core.dll", "PySide6/plugins/platforms/qwindows.dll",
             "transcribe_cpp_native/_native/ggml.dll", "vcruntime140.dll")
    assert _kept(*names) == list(names)
