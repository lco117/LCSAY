from __future__ import annotations

from lcsay import models


def test_mirrors_are_ordered_and_labelled(monkeypatch):
    names = [m["name"] for m in models.MIRRORS]
    # 配了魔搭仓就是首选（内地 CDN 快一个量级），否则 hf-mirror 打头
    first = "modelscope" if models.modelscope_url() else "hf-mirror"
    assert names[0] == first, names
    assert "hf-mirror" in names
    assert "huggingface" in names
    for item in models.MIRRORS:
        assert item["label"]
        assert models.QWEN3_FILE in item["url"]
    monkeypatch.setenv(models.MIRROR_URL_ENV, "https://example.invalid/x.gguf")
    custom = models.build_mirrors()
    assert custom[0]["name"] == "custom"          # 环境变量能顶到最前面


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


def test_sha256_matches_hashlib(tmp_path):
    import hashlib

    target = tmp_path / "sample.bin"
    payload = b"x" * 100_000
    target.write_bytes(payload)
    assert models.sha256_of(target) == hashlib.sha256(payload).hexdigest()


def test_sha256_from_headers_understands_hf_etags():
    digest = "a" * 64
    assert models.sha256_from_headers({"X-Linked-Etag": f'"{digest}"'}) == digest
    assert models.sha256_from_headers({"ETag": f"W/\"{digest}\""}) == digest
    assert models.sha256_from_headers({"ETag": f'"sha256:{digest}"'}) == digest
    assert models.sha256_from_headers({"ETag": '"d41d8cd98f00b204e9800998ecf8427e"'}) == ""
    assert models.sha256_from_headers({}) == ""


def test_pinned_hash_is_a_real_sha256():
    assert len(models.QWEN3_SHA256) == 64
    int(models.QWEN3_SHA256, 16)


def test_expected_hash_prefers_pin(monkeypatch):
    monkeypatch.setattr(models, "QWEN3_SHA256", "b" * 64)
    # 有钉值时不该发任何请求
    assert models.expected_sha256(models.MIRRORS[0], None) == "b" * 64


def test_hash_skip_env(monkeypatch):
    monkeypatch.delenv(models.SKIP_HASH_ENV, raising=False)
    assert models.hash_check_disabled() is False
    monkeypatch.setenv(models.SKIP_HASH_ENV, "1")
    assert models.hash_check_disabled() is True
