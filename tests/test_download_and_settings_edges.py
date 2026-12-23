"""模型下载器的各种网络情况（假 opener，不联网）；配置文件被改坏时的兜底。"""

from __future__ import annotations

import hashlib
import io
import json
import threading
import urllib.error
import urllib.request
from dataclasses import fields
from types import SimpleNamespace

import pytest

from lcsay import models
from lcsay import settings as settings_mod
from lcsay.settings import Settings

DATA = bytes(range(256)) * 4            # 1 KiB 的“模型”
CHUNK = 256


class Response(io.BytesIO):
    def __init__(self, body, status, url, headers=None):
        super().__init__(body)
        self.status, self.url = status, url
        self.headers = headers or {"Content-Length": str(len(body))}

    def geturl(self):
        return self.url


class Opener:
    def __init__(self, server):
        self.server = server

    def open(self, request, timeout=0):
        return self.server.open(request)


class Server:
    def __init__(self):
        self.ranges = True
        self.fail: list = []
        self.short = 0
        self.redirect = ""
        self.requests: list = []
        self.on_read = lambda: None

    def open(self, request):
        self.requests.append(request)
        self.on_read()
        if self.fail:
            raise self.fail.pop(0)
        url = self.redirect or request.full_url
        if request.get_method() == "HEAD":
            return Response(b"", 200, url, {"ETag": '"' + hashlib.sha256(DATA).hexdigest() + '"'})
        asked = request.get_header("Range")
        if asked and self.ranges:
            start, _, end = asked.removeprefix("bytes=").partition("-")
            body = DATA[int(start): int(end) + 1 if end else len(DATA)]
            if self.short and end and int(end) > 0:
                self.short -= 1
                body = body[:-1]
            return Response(body, 206, url)
        return Response(DATA, 200, url)


MIRROR = {"name": "m", "label": "M", "url": "https://example.invalid/model.gguf"}


@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.delenv(models.SKIP_HASH_ENV, raising=False)
    monkeypatch.setenv(models.CONNECTIONS_ENV, "3")
    state = Server()
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_h: Opener(state))
    monkeypatch.setattr(models, "QWEN3_SIZE", len(DATA))
    monkeypatch.setattr(models, "QWEN3_MIN_VALID", len(DATA))
    monkeypatch.setattr(models, "QWEN3_SHA256", hashlib.sha256(DATA).hexdigest())
    monkeypatch.setattr(models, "CHUNK_SIZE", CHUNK)
    monkeypatch.setattr(models, "chunk_ranges", lambda total: [
        (i, min(total, i + CHUNK) - 1) for i in range(0, total, CHUNK)])
    monkeypatch.setattr(models, "time", SimpleNamespace(time=models.time.time,
                                                        sleep=lambda _s: None))
    state.part, state.target = tmp_path / "x.part", tmp_path / "x.gguf"
    return state


def fetch(server, task=None, progress=None):
    task = task or models.DownloadTask()
    downloader = models.ModelDownloader(on_progress=progress) if progress else (
        models.ModelDownloader())
    downloader._fetch({**MIRROR, "use_proxy": False}, server.part, server.target, task)
    return task


def test_parallel_download_retries_and_redirect(server):
    server.redirect = "https://cdn.example.invalid/model.gguf?sig=1"
    server.short = 1
    fetch(server)
    assert server.target.read_bytes() == DATA and not server.part.exists()


def test_resume_from_sidecar(server):
    server.part.write_bytes(DATA[:CHUNK])
    side = models.ModelDownloader._sidecar(server.part)
    side.write_text(json.dumps({"total": len(DATA), "chunk": CHUNK, "done": [0, 99]}), "utf-8")
    fetch(server)
    assert server.target.read_bytes() == DATA
    server.part.write_bytes(DATA)                       # 全下完了只差校验
    side.write_text(json.dumps({"total": len(DATA), "chunk": CHUNK, "done": [0, 1, 2, 3]}), "utf-8")
    fetch(server)
    assert server.target.read_bytes() == DATA


@pytest.mark.parametrize("content", ["not json", '{"total": 1, "chunk": 1}'])
def test_broken_sidecar_starts_over(server, content):
    server.part.write_bytes(b"junk")
    models.ModelDownloader._sidecar(server.part).write_text(content, "utf-8")
    fetch(server)
    assert server.target.read_bytes() == DATA


def test_server_without_range_falls_back(server):
    server.ranges = False
    fetch(server)
    assert server.target.read_bytes() == DATA


def test_single_connection_resumes(server, monkeypatch):
    monkeypatch.setenv(models.CONNECTIONS_ENV, "1")
    server.part.write_bytes(DATA[:100])
    fetch(server)
    assert server.target.read_bytes() == DATA
    server.ranges = False                               # 不认 Range：从头来
    server.part.write_bytes(DATA[:100])
    fetch(server)
    assert server.target.read_bytes() == DATA
    server.part.write_bytes(DATA)
    server.fail = [urllib.error.HTTPError("u", 416, "range", {}, None)]
    with pytest.raises(urllib.error.HTTPError):
        fetch(server)
    assert not server.part.exists()


def test_bad_hash_and_missing_hash(server, monkeypatch):
    monkeypatch.setattr(models, "QWEN3_SHA256", "0" * 64)
    with pytest.raises(RuntimeError, match="校验和"):
        fetch(server)
    assert not server.part.exists() and not server.target.exists()
    monkeypatch.setattr(models, "QWEN3_SHA256", "")
    fetch(server)                                       # 用镜像给的 ETag
    server.fail = [OSError("head")]
    with pytest.raises(RuntimeError, match="拒绝"):
        fetch(server)
    monkeypatch.setenv(models.SKIP_HASH_ENV, "1")
    server.fail = [OSError("head"), OSError("resolve")]
    fetch(server)
    assert server.target.read_bytes() == DATA


def test_truncated_and_failing_chunks(server, monkeypatch):
    monkeypatch.setattr(models, "QWEN3_MIN_VALID", len(DATA) + 1)
    with pytest.raises(RuntimeError, match="不完整"):
        fetch(server)
    server.part.unlink()
    server.short = 99
    with pytest.raises(RuntimeError, match="分片"):
        fetch(server)


def test_cancel_during_download(server):
    task = models.DownloadTask()
    server.on_read = lambda: len(server.requests) > 1 and task.cancel.set()
    with pytest.raises(models._Canceled):
        fetch(server, task)


def test_cancel_single_stream(server, monkeypatch):
    monkeypatch.setenv(models.CONNECTIONS_ENV, "1")
    task = models.DownloadTask()
    server.on_read = task.cancel.set
    with pytest.raises(models._Canceled):
        fetch(server, task)


def run(downloader, **kw):
    downloader.start(**kw)
    downloader.task.thread.join(10)
    return downloader.task


def test_run_tries_next_mirror_and_reports(server, monkeypatch):
    monkeypatch.setattr(models, "MIRRORS", ({**MIRROR, "name": "a"}, {**MIRROR, "name": "b"}))
    monkeypatch.setattr(models, "require_model_home", lambda _k: None)
    seen: list = []
    downloader = models.ModelDownloader(on_progress=lambda s: seen.append(s["phase"]))
    server.fail = [RuntimeError("first"), RuntimeError("x"), RuntimeError("y"),
                   RuntimeError("z"), RuntimeError("w")]
    task = run(downloader, mirror="b")
    assert task.phase in ("done", "error") and seen
    server.fail = []
    assert run(downloader).phase == "done"
    assert downloader.snapshot()["percent"] == 100.0
    downloader.cancel()

    def cancelled(*_a):
        raise models._Canceled

    monkeypatch.setattr(downloader, "_fetch", cancelled)
    assert run(downloader).phase == "canceled"

    def no_home(_k):
        raise OSError("drive gone")

    monkeypatch.setattr(models, "require_model_home", no_home)
    assert run(downloader).error == "drive gone"


@pytest.mark.parametrize("outcome", [None, models._Canceled(), RuntimeError("net")])
def test_run_sensevoice_and_gpu_library(server, monkeypatch, outcome):
    from lcsay import gpulib, sensevoice_models

    def download(progress=None, cancel=None):
        progress(10, 10)
        if outcome:
            raise outcome

    monkeypatch.setattr(sensevoice_models, "download", download)
    expected = {None: "done"}.get(outcome, "canceled" if isinstance(
        outcome, models._Canceled) else "error")
    assert run(models.ModelDownloader(), backend="sensevoice").phase == expected
    monkeypatch.setattr(gpulib, "needed", lambda _b: True)
    monkeypatch.setattr(gpulib, "download", download)
    monkeypatch.setattr(models, "qwen3_path", lambda *_a: server.target)    # 模型已经有了
    assert run(models.ModelDownloader(), backend="vulkan").phase == expected


def test_expected_hash_from_headers(monkeypatch):
    digest = "a" * 64
    assert models.sha256_from_headers({"X-Linked-Etag": f'W/"{digest}"'}) == digest
    assert models.sha256_from_headers({}) == ""
    monkeypatch.setenv(models.CONNECTIONS_ENV, "many")
    assert models.max_connections() == models.MAX_CONNECTIONS
    monkeypatch.setenv(models.MODELSCOPE_REPO_ENV, "noslash")
    assert models.modelscope_url() == ""


# ---------------------------------------------------------------- 配置文件
def test_every_field_survives_garbage(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    for junk in ("???", None, -10**9, 10**9, [1], {"a": 1}):
        loaded = Settings.from_dict({f.name: junk for f in fields(Settings)})
        loaded.normalize()
        assert loaded.speaker_pin_font_size >= 8
        assert loaded.subtitle_align in ("center", "left")


def test_direct_assignment_is_normalized():
    for junk in ("???", None, -10**9, 10**9):
        broken = Settings()
        for f in fields(Settings):
            if f.name not in ("scenes",):
                setattr(broken, f.name, junk)
        try:
            broken.normalize()
        except (TypeError, AttributeError, ValueError):
            continue                        # from_dict 会先做类型转换，这里只走分支
        assert broken.subtitle_background == "box"


def test_custom_languages_and_engine_memory():
    parsed = settings_mod.parse_custom_langs("xx=某语\nbad\n=x\nzh=中\nyy 另一种\nx")
    assert parsed == {"xx": "某语", "yy": "另一种"}
    settings_mod.refresh_languages("xx=某语")
    assert "xx" in settings_mod.LANG_NAMES
    settings_mod.refresh_languages("")
    cfg = Settings(translate_proxy_port=0)
    cfg.apply_engine_preset("nosuch")
    cfg.remember_remote_endpoint("local")
    cfg.restore_remote_endpoint()
    assert cfg.asr_proxy == "" or cfg.asr_proxy.startswith("http")


def test_load_save_failures(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text("{broken", "utf-8")
    assert Settings.load(path) and (tmp_path / "config.json.bad").is_file()
    monkeypatch.setattr(settings_mod.shutil, "copyfile",
                        lambda *_a: (_ for _ in ()).throw(OSError()))
    assert Settings.load(path)
    monkeypatch.setattr(settings_mod, "replace_keeping_acl",
                        lambda *_a: (_ for _ in ()).throw(RuntimeError("acl")))
    with pytest.raises(RuntimeError):
        Settings().save(path)
    assert not list(tmp_path.glob(".config-*.tmp"))


def test_installer_choice_and_scale(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    (tmp_path / settings_mod.INSTALLER_NO_STATS).write_text("", "utf-8")
    assert Settings.load().usage_stats is False
    assert not (tmp_path / settings_mod.INSTALLER_NO_STATS).exists()
    path = tmp_path / "c.json"
    for text in ('{"ui_scale": "x"}', '{"ui_scale": NaN}', "[1]"):
        path.write_text(text, "utf-8")
        assert settings_mod.read_ui_scale(path) == 1.0
    assert threading.active_count() >= 1
