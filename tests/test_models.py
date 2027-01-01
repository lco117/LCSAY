from __future__ import annotations

from typing import ClassVar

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


def test_speaker_download_can_be_cancelled_without_network(monkeypatch, tmp_path):
    """按了中断就不再换线路重试：DownloadCanceled 不是 OSError，别被吞。"""
    import threading

    from lcsay import local_models

    event = threading.Event()
    event.set()
    target = tmp_path / "model.gguf"
    try:
        local_models._download("https://example.invalid/model.gguf", target, 1024,
                               "a" * 64, cancel=event)
    except local_models.DownloadCanceled:
        pass
    else:                                       # pragma: no cover - 走不到
        raise AssertionError("按了中断还继续下")
    assert not target.exists()


def test_ocr_download_reports_cancel(monkeypatch, tmp_path):
    """图像识别的下载循环里也要看中断标志（半截 .part 留着续传）。"""
    import threading

    from lcsay import ocr_models

    event = threading.Event()
    event.set()

    class FakeResponse:
        headers: ClassVar[dict] = {"Content-Length": "1024"}

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self, _n):
            return b"x" * 16

    monkeypatch.setattr("lcsay.downloader._open", lambda *_a, **_kw: FakeResponse())
    monkeypatch.setattr(ocr_models, "ocr_dir", lambda: tmp_path)
    try:
        ocr_models._download("org/repo", "det.onnx", tmp_path / "det.onnx", 1024,
                             "a" * 64, cancel=event)
    except ocr_models.DownloadCanceled:
        pass
    else:                                       # pragma: no cover - 走不到
        raise AssertionError("按了中断还继续写文件")


# ---------------------------------------------------------------- 两个大小的 Qwen3-ASR
def test_the_larger_model_has_its_own_file_and_addresses(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    small, large = models.qwen3_model(), models.qwen3_model("1.7b")
    assert small.file == models.QWEN3_FILE and models.qwen3_model("没有这个") == small
    assert large.size == 1_517_290_464 and len(large.sha256) == 64
    assert large.min_valid < large.size and models.qwen3_target("1.7b").name == large.file
    status = models.model_status("vulkan", "1.7b")
    assert status["filename"] == large.file and not status["present"]
    assert models.model_status("sensevoice", "1.7b")["filename"].startswith("SenseVoice")
    for mirror in models.mirrors_for("1.7b"):
        assert large.file in mirror["url"] and small.file not in mirror["url"]
    assert models.expected_sha256({}, None, "1.7b") == large.sha256
    assert models.mirrors_for() is models.MIRRORS


def test_a_custom_address_is_only_used_for_its_own_file(monkeypatch):
    monkeypatch.setenv(models.MIRROR_URL_ENV, "https://example.invalid/" + models.QWEN3_FILE)
    monkeypatch.setenv(models.MODELSCOPE_REPO_ENV, "someone/else")
    assert models.build_mirrors()[0]["name"] == "custom"
    names = [m["name"] for m in models.build_mirrors("1.7b")]
    assert "custom" not in names and "someone/else" not in models.modelscope_url("1.7b")
    monkeypatch.setenv(models.MIRROR_URL_ENV,
                       "https://example.invalid/" + models.QWEN3_LARGE.file)
    assert models.build_mirrors("1.7b")[0]["name"] == "custom"


def test_downloader_fetches_the_chosen_size(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    fetched: list = []

    def fetch(_self, mirror, part, target, task):
        fetched.append((mirror["url"], target.name, task.total_bytes))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x")

    monkeypatch.setattr(models.ModelDownloader, "_fetch", fetch)
    downloader = models.ModelDownloader()
    downloader.start("huggingface", model="1.7b")
    downloader.task.thread.join(10)
    (url, name, total), = fetched
    assert "1.7B" in url and name == models.QWEN3_LARGE.file
    assert total == models.QWEN3_LARGE.size and downloader.task.phase == "done"


def test_image_model_is_fetched_by_one_side_at_a_time(monkeypatch):
    """「屏幕翻译」页和看名牌可能同时来下：后来的等前一个，不抢同一个半截文件。"""
    import threading
    import time

    from lcsay import ocr_models

    running: list[int] = []
    peak: list[int] = []

    def fetch(_progress, _cancel):
        running.append(1)
        peak.append(len(running))
        time.sleep(0.05)
        running.pop()
        return {}

    monkeypatch.setattr(ocr_models, "require_model_home", lambda _key: None)
    monkeypatch.setattr(ocr_models, "_download_all", fetch)
    threads = [threading.Thread(target=ocr_models.download) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert peak == [1, 1, 1]


def test_cohere_nano_is_a_third_choice(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    nano = models.qwen3_model("cohere-nano")
    assert nano is models.COHERE_NANO and nano.min_valid < nano.size and len(nano.sha256) == 64
    assert models.qwen3_target("cohere-nano").name == nano.file
    assert all(nano.file in m["url"] for m in models.mirrors_for("cohere-nano"))
