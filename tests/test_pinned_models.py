"""本地翻译模型 / llama.cpp 运行时 / OCR 模型：版本与哈希钉死、安装状态按精确大小判断。"""

from __future__ import annotations

import io
import re
import tarfile
import zipfile

import pytest

from lcsay import local_models, ocr_models
from lcsay.downloader import UnsafeArchive

HEX64 = re.compile(r"[0-9a-f]{64}")


def _write_archive(target, files: dict[str, bytes]) -> None:
    """按这个系统的包格式写一个压缩包。"""
    if target.name.endswith(".zip"):
        with zipfile.ZipFile(target, "w") as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        return
    with tarfile.open(target, "w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            archive.addfile(info, io.BytesIO(data))


#: 程序在包里的位置（Linux 的包多一层目录）
SERVER = ("llama-server.exe" if local_models.RUNTIME_ASSET_KEY.startswith("win")
          else f"llama-{local_models.RUNTIME_TAG}/llama-server")


def test_every_model_and_runtime_has_pinned_size_and_hash():
    assert set(local_models.QUANT_SHA256) == set(local_models.QUANT_FILES)
    assert all(HEX64.fullmatch(v) for v in local_models.QUANT_SHA256.values())
    for name, size, sha in local_models.RUNTIME_ASSETS.values():
        assert name.startswith(f"llama-{local_models.RUNTIME_TAG}-") and size > 0
        assert HEX64.fullmatch(sha)
    for _kind, _repo, _name, size, sha in ocr_models.FILES:
        assert size > 0 and HEX64.fullmatch(sha)


def test_runtime_asset_url_is_pinned_tag_without_asking_github_api(monkeypatch):
    def forbidden(*_a, **_k):
        raise AssertionError("不该再去问 GitHub API 取「最新版」")

    monkeypatch.setattr("urllib.request.urlopen", forbidden)
    asset = local_models._pick_asset()
    assert asset["tag"] == local_models.RUNTIME_TAG
    assert asset["url"] == (f"https://github.com/ggml-org/llama.cpp/releases/download/"
                            f"{local_models.RUNTIME_TAG}/{asset['name']}")
    assert HEX64.fullmatch(asset["sha256"])


def test_model_installed_means_exact_size_not_99_percent(tmp_path, monkeypatch):
    monkeypatch.setattr(local_models, "model_dir", lambda: tmp_path)
    name, size = local_models.QUANT_FILES["small"]
    target = tmp_path / name
    with open(target, "wb") as fh:
        fh.truncate(int(size * 0.997))                     # 以前 99.5% 就算装好了
    assert local_models.model_status("small")["installed"] is False
    with open(target, "wb") as fh:
        fh.truncate(size)
    assert local_models.model_status("small")["installed"] is True


def test_ocr_status_requires_exact_sizes(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr_models, "ocr_dir", lambda: tmp_path)
    for kind, _repo, name, size, _sha in ocr_models.FILES:
        with open(ocr_models._target_for(kind, name), "wb") as fh:
            fh.truncate(size)
    assert ocr_models.status()["installed"] is True
    with open(ocr_models.det_path(), "wb") as fh:
        fh.truncate(ocr_models.FILES[0][3] - 1)            # 差一个字节也不算
    assert ocr_models.status()["installed"] is False


def test_ensure_runtime_refuses_zip_slip_archive(tmp_path, monkeypatch):
    """下载来的 zip 里带 ../：整个拒绝，不往运行时目录外写任何东西。"""
    monkeypatch.setattr(local_models, "runtime_root", lambda: tmp_path / "runtime")
    (tmp_path / "runtime").mkdir()

    def fake_download(url, target, size, sha256, **_kw):
        _write_archive(target, {SERVER: b"MZ", "../../evil.dll": b"x"})
        return target

    monkeypatch.setattr(local_models, "_download", fake_download)
    with pytest.raises(UnsafeArchive):
        local_models.ensure_runtime()
    assert not (tmp_path / "evil.dll").exists()
    assert not list((tmp_path / "runtime").rglob("llama-server*"))


def test_ensure_runtime_extracts_good_archive_and_removes_zip(tmp_path, monkeypatch):
    monkeypatch.setattr(local_models, "runtime_root", lambda: tmp_path / "runtime")
    (tmp_path / "runtime").mkdir()
    seen = {}

    def fake_download(url, target, size, sha256, **_kw):
        seen.update(url=url, size=size, sha256=sha256)
        _write_archive(target, {SERVER: b"MZ"})
        return target

    monkeypatch.setattr(local_models, "_download", fake_download)
    result = local_models.ensure_runtime()
    assert result["ok"] and result["tag"] == local_models.RUNTIME_TAG
    assert HEX64.fullmatch(seen["sha256"]) and seen["size"] > 0     # 钉值确实传进了下载器
    assert result["exe"].endswith(SERVER.rsplit("/", 1)[-1])
    assert not [p for p in (tmp_path / "runtime").rglob("*") if p.suffix in (".zip", ".gz")]
