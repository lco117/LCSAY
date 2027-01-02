"""显卡加速库按需下载：镜像顺序、钉值、取文件、降级、运行目录与升级清理。"""

from __future__ import annotations

import hashlib
import io
import os
import re
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from lcsay import downloader, gpulib, models

ROOT = Path(__file__).resolve().parents[1]
DLL_BYTES = b"fake vulkan library" * 100


def _wheel() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(gpulib.DLL_MEMBER, DLL_BYTES)
    return buffer.getvalue()


@pytest.fixture
def fake(monkeypatch, tmp_path):
    """没带 vulkan 库的「打包环境」+ 一个假轮子。"""
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path / "home"))
    for name in (gpulib.ENV_LIBRARY, gpulib.ENV_OURS):
        monkeypatch.delenv(name, raising=False)
    bundled = tmp_path / "bundled"
    bundled.mkdir()
    (bundled / "transcribe.dll").write_bytes(b"core")
    monkeypatch.setattr(gpulib, "bundled_dir", lambda: bundled)
    monkeypatch.delitem(sys.modules, "transcribe_cpp", raising=False)
    wheel = _wheel()
    monkeypatch.setattr(gpulib, "WHEEL_SIZE", len(wheel))
    monkeypatch.setattr(gpulib, "WHEEL_SHA256", hashlib.sha256(wheel).hexdigest())
    monkeypatch.setattr(gpulib, "DLL_SIZE", len(DLL_BYTES))
    monkeypatch.setattr(gpulib, "DLL_SHA256", hashlib.sha256(DLL_BYTES).hexdigest())
    seen: list[str] = []
    good = {"hosts": ("mirrors.cloud.tencent.com",)}

    def open_(request, _timeout):
        seen.append(request.full_url)
        if not any(host in request.full_url for host in good["hosts"]):
            raise OSError("mirror down")
        response = io.BytesIO(wheel)
        response.status = 200
        response.headers = {"Content-Length": str(len(wheel))}
        return response

    monkeypatch.setattr(downloader, "_open", open_)
    yield {"seen": seen, "good": good, "bundled": bundled}
    os.environ.pop(gpulib.ENV_LIBRARY, None)
    os.environ.pop(gpulib.ENV_OURS, None)


def test_mirror_order_official_index_last():
    hosts = [re.sub(r"^https://([^/]+).*", r"\1", url) for url in gpulib.urls()]
    assert hosts == ["pypi.tuna.tsinghua.edu.cn", "mirrors.aliyun.com",
                     "mirrors.cloud.tencent.com", "mirrors.ustc.edu.cn",
                     "files.pythonhosted.org"]
    assert all(url.endswith(gpulib.WHEEL_PATH) for url in gpulib.urls())


def test_pinned_version_matches_dependency_lock():
    for name in ("requirements.txt", "requirements-lock.txt"):
        text = (ROOT / name).read_text(encoding="utf-8")
        found = re.findall(r"^transcribe-cpp(?:-native)?==([\d.]+)", text, re.M)
        assert found and set(found) == {gpulib.TRANSCRIBE_VERSION}, name
    lock = (ROOT / "requirements-lock.txt").read_text(encoding="utf-8")
    assert gpulib.WHEEL_SHA256 in lock


def test_download_falls_through_mirrors_in_order(fake):
    assert gpulib.needed("vulkan") and not gpulib.needed("cpu")
    assert gpulib.effective_backend("vulkan") == ("cpu", "missing")
    path = gpulib.download()
    assert path.read_bytes() == DLL_BYTES
    assert fake["seen"] == gpulib.urls()[:3]
    assert gpulib.installed() and gpulib.effective_backend("vulkan") == ("vulkan", "")
    assert not list(path.parent.parent.glob("download/*"))


def test_tampered_library_is_not_installed(fake, monkeypatch):
    monkeypatch.setattr(gpulib, "DLL_SHA256", "0" * 64)
    with pytest.raises(OSError):
        gpulib.download()
    assert not gpulib.installed()
    assert not list(gpulib.runtime_dir().glob("*"))


def test_prepare_points_runtime_at_data_dir(fake):
    gpulib.prepare()
    assert gpulib.ENV_LIBRARY not in os.environ          # 还没下载：不动
    gpulib.download()
    gpulib.prepare()
    library = Path(os.environ[gpulib.ENV_LIBRARY])
    assert library.parent == gpulib.runtime_dir()
    assert library.read_bytes() == b"core"
    assert (library.parent / gpulib.DLL).read_bytes() == DLL_BYTES


def test_inherited_runtime_from_previous_version_is_dropped(fake, monkeypatch):
    monkeypatch.setenv(gpulib.ENV_LIBRARY, "C:/old/transcribe.dll")
    monkeypatch.setenv(gpulib.ENV_OURS, "C:/old/transcribe.dll")
    gpulib.prepare()
    assert gpulib.ENV_LIBRARY not in os.environ


def test_restart_needed_when_runtime_was_already_loaded(fake, monkeypatch):
    monkeypatch.setitem(sys.modules, "transcribe_cpp", object())
    gpulib.download()
    assert gpulib.restart_required()
    assert gpulib.effective_backend("vulkan") == ("cpu", "restart")


def test_activate_registers_vulkan_in_process_without_restart(fake, monkeypatch):
    """库下好时 transcribe_cpp 已经 import 过（早先按 CPU 载入的）：就地注册后端，不用重启。"""
    gpulib.download()
    seen: list[bytes] = []

    class FakeLib:
        def transcribe_init_backends(self, path: bytes) -> int:
            seen.append(path)
            return 0

    fake_mod = SimpleNamespace(
        _lib=FakeLib(),
        backend_available=lambda name: name == "vulkan")
    monkeypatch.setitem(sys.modules, "transcribe_cpp", fake_mod)
    assert gpulib.restart_required()
    assert gpulib.activate() is True
    assert seen == [os.fspath(gpulib.runtime_dir()).encode("utf-8")]
    assert not gpulib.restart_required()
    assert gpulib.effective_backend("vulkan") == ("vulkan", "")
    library = Path(os.environ[gpulib.ENV_LIBRARY])
    assert library == gpulib.runtime_dir() / "transcribe.dll"
    assert library.read_bytes() == b"core"


def test_activate_failure_keeps_restart_needed(fake, monkeypatch):
    """就地注册没成功：照旧退回 CPU，并保留「重启后生效」这条路。"""
    gpulib.download()
    fake_mod = SimpleNamespace(
        _lib=SimpleNamespace(transcribe_init_backends=lambda _path: 3),
        backend_available=lambda _name: False)
    monkeypatch.setitem(sys.modules, "transcribe_cpp", fake_mod)
    assert gpulib.activate() is False
    assert gpulib.restart_required()
    assert gpulib.effective_backend("vulkan") == ("cpu", "restart")
    assert gpulib.ENV_OURS not in os.environ


def test_activate_before_import_points_runtime_at_data_dir(fake):
    """还没 import 过：activate 只把运行目录指好，import 时就直接带上 vulkan。"""
    gpulib.download()
    assert gpulib.activate() is True
    assert os.environ[gpulib.ENV_LIBRARY] == str(gpulib.runtime_dir() / "transcribe.dll")
    assert os.environ[gpulib.ENV_OURS] == os.environ[gpulib.ENV_LIBRARY]


def test_activate_without_library_is_false(fake):
    assert gpulib.activate() is False


def test_downloader_fetches_only_the_library_when_model_exists(fake, monkeypatch, tmp_path):
    monkeypatch.setattr(models, "qwen3_path", lambda *_a: tmp_path / "model.gguf")
    loader = models.ModelDownloader()
    monkeypatch.setattr(loader, "_fetch", lambda *_a: pytest.fail("模型不该重下"))
    loader.start(backend="vulkan")
    loader.task.thread.join(10)
    assert loader.task.phase == "done", loader.task.to_dict()
    assert loader.task.to_dict()["percent"] == 100.0
    assert gpulib.installed()


def test_library_failure_still_downloads_model(fake, monkeypatch):
    fake["good"]["hosts"] = ()
    monkeypatch.setattr(models, "qwen3_path", lambda *_a: None)
    fetched = []
    loader = models.ModelDownloader()
    monkeypatch.setattr(loader, "_fetch", lambda *_a: fetched.append(1))
    monkeypatch.setattr(models, "human_mb", lambda _n: "x")
    monkeypatch.setattr(models, "qwen3_target", lambda *_a: Path(__file__))
    loader.start(backend="vulkan")
    loader.task.thread.join(10)
    assert fetched and loader.task.phase == "done" and loader.task.warning


def test_upgrade_cleanup_moves_old_library_and_removes_leftovers(fake, monkeypatch, tmp_path):
    app = tmp_path / "app"
    internal = app / "_internal"
    native = internal / "transcribe_cpp_native" / "_native"
    native.mkdir(parents=True)
    (native / gpulib.DLL).write_bytes(DLL_BYTES)
    (internal / "openai").mkdir()
    (internal / "openai" / "x.pyd").write_bytes(b"x")
    (internal / "keep.dll").write_bytes(b"k")
    monkeypatch.setattr(gpulib, "is_frozen", lambda: True)
    monkeypatch.setattr(gpulib, "exe_dir", lambda: app)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)
    gpulib.cleanup_install()
    assert not (native / gpulib.DLL).exists() and not (internal / "openai").exists()
    assert (internal / "keep.dll").exists()
    assert (gpulib.runtime_dir() / gpulib.DLL).read_bytes() == DLL_BYTES


def test_upgrade_cleanup_removes_stale_transcribe_metadata(fake, monkeypatch, tmp_path):
    """从 0.4.2 覆盖升到 0.6.0 后旧 transcribe 包的 dist-info 还在：importlib.metadata
    会先读到 0.4.2，和新的原生库对不上，加载模型时报 transcribe-cpp is 0.4.2.x。"""
    app = tmp_path / "app"
    internal = app / "_internal"
    internal.mkdir(parents=True)
    for name in ("transcribe_cpp", "transcribe_cpp_native"):
        (internal / f"{name}-0.4.2.dist-info").mkdir()
        (internal / f"{name}-{gpulib.TRANSCRIBE_VERSION}.dist-info").mkdir()
    monkeypatch.setattr(gpulib, "is_frozen", lambda: True)
    monkeypatch.setattr(gpulib, "exe_dir", lambda: app)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)
    gpulib.cleanup_install()
    assert not (internal / "transcribe_cpp-0.4.2.dist-info").exists()
    assert not (internal / "transcribe_cpp_native-0.4.2.dist-info").exists()
    assert (internal / f"transcribe_cpp-{gpulib.TRANSCRIBE_VERSION}.dist-info").is_dir()
    assert (internal / f"transcribe_cpp_native-{gpulib.TRANSCRIBE_VERSION}.dist-info").is_dir()
