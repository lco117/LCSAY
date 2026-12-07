"""SenseVoice 模型下载：线路顺序、钉值、跳过已下好的文件。不碰网络。"""

from __future__ import annotations

import itertools

import pytest

from lcsay import sensevoice_models as svm


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.delenv(svm.REPO_ENV, raising=False)
    return tmp_path


def test_pinned_hashes_and_sizes():
    for name, size, sha in svm.FILES:
        assert size > 0 and len(sha) == 64, name
    assert sum(size for _n, size, _s in svm.FILES) == svm.TOTAL_BYTES


def test_official_repo_first(home, monkeypatch):
    assert svm.repos()[0] == "iic/SenseVoiceSmall-onnx"
    monkeypatch.setattr(svm, "MIRROR_REPO", "someone/SenseVoiceSmall-onnx")
    assert svm.repos() == ["iic/SenseVoiceSmall-onnx", "someone/SenseVoiceSmall-onnx"]


def test_env_repo_goes_first_and_dedupes(home, monkeypatch):
    monkeypatch.setenv(svm.REPO_ENV, "me/sv/")
    monkeypatch.setattr(svm, "MIRROR_REPO", "me/sv")
    assert svm.repos() == ["me/sv", "iic/SenseVoiceSmall-onnx"]


def test_urls_point_at_modelscope_file_api(home):
    url = svm.urls_for("am.mvn")[0]
    assert url.startswith("https://modelscope.cn/api/v1/models/iic/SenseVoiceSmall-onnx/repo")
    assert url.endswith("FilePath=am.mvn")


def test_status_and_path_when_missing(home):
    assert svm.model_path() is None
    st = svm.status()
    assert st["installed"] is False and st["present_bytes"] == 0


def test_download_skips_present_and_passes_pins(home, monkeypatch):
    calls = []

    def fake_download(urls, target, *, size, sha256, progress=None, cancel=None, timeout=60.0):
        calls.append((target.name, size, sha256, list(urls)))
        target.write_bytes(b"x" * size)
        if progress:
            progress(size, size)
        return target

    monkeypatch.setattr(svm, "download_file", fake_download)
    svm.model_dir().mkdir(parents=True)
    (svm.model_dir() / "am.mvn").write_bytes(b"x" * 11_203)      # 已经下好的不再下

    seen = []
    result = svm.download(progress=lambda have, total: seen.append((have, total)))
    assert result["ok"] is True
    assert [c[0] for c in calls] == ["model_quant.onnx", "tokens.json"]
    for name, size, sha, _urls in calls:
        assert (name, size, sha) in svm.FILES
    assert seen[-1] == (svm.TOTAL_BYTES, svm.TOTAL_BYTES)
    assert all(a <= b for (a, _), (b, _) in itertools.pairwise(seen))   # 进度只增不减
    assert svm.model_path() == svm.model_dir()
