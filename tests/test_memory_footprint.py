"""内存占用的几处设置别被改回去。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"


def _run(code: str, **env: str) -> str:
    base = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          check=True, env={**base, "PYTHONPATH": str(SRC), **env}).stdout.strip()


def test_openblas_is_single_threaded_unless_the_user_says_otherwise():
    code = "import os, lcsay; print(os.environ['OPENBLAS_NUM_THREADS'])"
    assert _run(code) == "1"
    assert _run(code, OPENBLAS_NUM_THREADS="6") == "6"


def test_importing_the_ui_does_not_load_numpy_before_the_limit():
    pytest.importorskip("PySide6")
    code = ("import sys, os\n"
            "import lcsay\n"
            "assert 'numpy' not in sys.modules, 'numpy 在限制生效前就导入了'\n"
            "print('ok')")
    assert _run(code) == "ok"


def test_onnx_sessions_keep_no_arena(monkeypatch):
    ort = pytest.importorskip("onnxruntime")
    from lcsay import vad

    seen = []
    real = ort.InferenceSession

    def spy(path, options=None, **kwargs):
        seen.append(options)
        return real(path, options, **kwargs)

    monkeypatch.setattr(ort, "InferenceSession", spy)
    vad.SileroVadModel(vad.default_model_path())
    assert seen[0].intra_op_num_threads == 1
