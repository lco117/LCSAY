from __future__ import annotations

from lcsay import models


def test_mirrors_are_ordered_and_labelled():
    names = [m["name"] for m in models.MIRRORS]
    assert names[0] == "hf-mirror"
    assert "huggingface" in names
    for item in models.MIRRORS:
        assert item["url"].endswith(models.QWEN3_FILE)
        assert item["label"]


def test_model_status_shape():
    status = models.model_status()
    for key in ("filename", "path", "present", "size", "size_label", "partial_bytes", "mirrors"):
        assert key in status
    assert status["filename"] == models.QWEN3_FILE


def test_env_home_moves_target_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    target = models.qwen3_target()
    assert target.parent == tmp_path / "models"
    assert target.name == models.QWEN3_FILE


def test_qwen3_path_none_when_nowhere(monkeypatch, tmp_path):
    """数据目录、cwd/models、HF 缓存都没有时要返回 None（用不存在的家目录模拟）。"""
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "nohome"))
    monkeypatch.setattr(models.Path, "home", classmethod(lambda cls: tmp_path / "nohome"))
    monkeypatch.chdir(tmp_path)
    assert models.qwen3_path() is None


def test_downloader_reports_error_without_network(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))

    def boom(*_a, **_kw):
        raise OSError("no network")

    downloader = models.ModelDownloader()
    monkeypatch.setattr(downloader, "_fetch", boom)
    downloader.start()
    for _ in range(50):
        if not downloader.running:
            break
        import time

        time.sleep(0.02)
    assert downloader.task.phase == "error"
    assert downloader.task.error
