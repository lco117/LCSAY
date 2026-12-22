"""分片并发下载 / 断点续传的端到端测试（本地 Range 服务器，不碰网络）。"""

from __future__ import annotations

import hashlib
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pytest

from lcsay import models

PAYLOAD = bytes((i * 31 + 7) & 0xFF for i in range(1_200_000))   # 1.14 MiB 假模型
CHUNK = 131_072                                                   # 128 KiB


class _Handler(BaseHTTPRequestHandler):
    payload = PAYLOAD
    ranges: ClassVar[list[tuple[int, int]]] = []
    lock = threading.Lock()

    def log_message(self, *_args):        # 静音
        pass

    def do_GET(self):
        raw = self.headers.get("Range") or ""
        if raw.startswith("bytes="):
            start_s, _, end_s = raw[6:].partition("-")
            start = int(start_s)
            end = int(end_s) if end_s else len(self.payload) - 1
            end = min(end, len(self.payload) - 1)
            with self.lock:
                self.ranges.append((start, end))
            body = self.payload[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(self.payload)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload)


@pytest.fixture()
def server():
    _Handler.ranges = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}/model.gguf"
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture()
def patched(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(models, "QWEN3_SIZE", len(PAYLOAD))
    monkeypatch.setattr(models, "QWEN3_MIN_VALID", 1024)
    monkeypatch.setattr(models, "CHUNK_SIZE", CHUNK)
    monkeypatch.setattr(models, "QWEN3_SHA256", hashlib.sha256(PAYLOAD).hexdigest())
    monkeypatch.setattr(models, "QWEN3_FILE", "fake-model.gguf")
    monkeypatch.setenv(models.CONNECTIONS_ENV, "4")
    return tmp_path


def _mirror(url: str) -> tuple[dict, ...]:
    return ({"name": "test", "label": "测试源", "url": url, "use_proxy": False},)


def _wait(downloader, seconds: float = 30.0) -> None:
    deadline = time.time() + seconds
    while downloader.running and time.time() < deadline:
        time.sleep(0.02)


def test_chunk_ranges_covers_file_exactly():
    total = 10
    edges = models.chunk_ranges(total, 4)
    assert edges == [(0, 3), (4, 7), (8, 9)]
    assert sum(e - s + 1 for s, e in edges) == total
    assert models.chunk_ranges(0) == []


def test_parallel_download_completes_and_verifies(server, patched, monkeypatch):
    monkeypatch.setattr(models, "MIRRORS", _mirror(server))
    downloader = models.ModelDownloader()
    downloader.start()
    _wait(downloader)

    assert downloader.task.phase == "done", downloader.task.to_dict()
    target = patched / "models" / "fake-model.gguf"
    assert target.read_bytes() == PAYLOAD
    assert not (patched / "models" / "fake-model.gguf.part").exists()
    assert not (patched / "models" / "fake-model.gguf.part.json").exists()
    real = [r for r in _Handler.ranges if r != (0, 0)]          # (0,0) 是解析 302 的探测
    assert sorted(real) == sorted(models.chunk_ranges(len(PAYLOAD)))
    assert downloader.task.speed_bps >= 0
    assert downloader.task.to_dict()["percent"] == 100.0


def test_progress_file_is_written_by_one_thread_at_a_time(server, patched, monkeypatch):
    """几路同时写断点记录会把它写花：中断后读不出来，只能从头下。"""
    monkeypatch.setattr(models, "MIRRORS", _mirror(server))
    real, busy, overlaps, sizes = models.ModelDownloader._save_done, [], [], []

    def save(self, side, total, count, done):
        overlaps.append(len(busy))
        busy.append(1)
        time.sleep(0.01)
        real(self, side, total, count, done)
        sizes.append(len(self._load_done(side, total, count)))
        busy.pop()

    monkeypatch.setattr(models.ModelDownloader, "_save_done", save)
    downloader = models.ModelDownloader()
    downloader.start()
    _wait(downloader)
    assert downloader.task.phase == "done" and len(sizes) > 1
    assert set(overlaps) == {0}
    assert sizes == sorted(sizes) and sizes[-1] == len(models.chunk_ranges(len(PAYLOAD)))


def test_resume_only_fetches_missing_chunks(server, patched, monkeypatch):
    monkeypatch.setattr(models, "MIRRORS", _mirror(server))
    edges = models.chunk_ranges(len(PAYLOAD), CHUNK)
    models_dir = patched / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    part = models_dir / "fake-model.gguf.part"
    # 预置：整文件长度 + 第 0 片已经是正确内容 + 断点记录里只有第 0 片
    buffer = bytearray(len(PAYLOAD))
    start, end = edges[0]
    buffer[start:end + 1] = PAYLOAD[start:end + 1]
    part.write_bytes(bytes(buffer))
    downloader = models.ModelDownloader()
    downloader._save_done(downloader._sidecar(part), len(PAYLOAD), len(edges), [0])

    downloader.start()
    _wait(downloader)

    assert downloader.task.phase == "done", downloader.task.to_dict()
    assert (models_dir / "fake-model.gguf").read_bytes() == PAYLOAD
    requested = {r for r in _Handler.ranges if r != (0, 0)}   # 去掉 302 探测请求
    assert (start, end) not in requested, "已完成的第 0 片不该再请求"
    assert len(requested) == len(edges) - 1


def test_bad_hash_is_rejected_and_cleaned(server, patched, monkeypatch):
    monkeypatch.setattr(models, "MIRRORS", _mirror(server))
    monkeypatch.setattr(models, "QWEN3_SHA256", "0" * 64)
    downloader = models.ModelDownloader()
    downloader.start()
    _wait(downloader)

    assert downloader.task.phase == "error"
    mapping = patched / "models"
    assert not (mapping / "fake-model.gguf").exists()
    assert not (mapping / "fake-model.gguf.part").exists()


def test_no_range_support_falls_back_to_stream(monkeypatch, tmp_path):
    """镜像回 200（不认 Range）时走单连接路径，照样能装好。"""
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(models, "QWEN3_SIZE", len(PAYLOAD))
    monkeypatch.setattr(models, "QWEN3_MIN_VALID", 1024)
    monkeypatch.setattr(models, "CHUNK_SIZE", CHUNK)
    monkeypatch.setattr(models, "QWEN3_SHA256", hashlib.sha256(PAYLOAD).hexdigest())
    monkeypatch.setattr(models, "QWEN3_FILE", "fake-model.gguf")
    monkeypatch.setenv(models.CONNECTIONS_ENV, "4")

    class _NoRangeHandler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
            self.wfile.write(PAYLOAD)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _NoRangeHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}/model.gguf"
        monkeypatch.setattr(models, "MIRRORS", _mirror(url))
        downloader = models.ModelDownloader()
        downloader.start()
        _wait(downloader)
        assert downloader.task.phase == "done", downloader.task.to_dict()
        assert (tmp_path / "models" / "fake-model.gguf").read_bytes() == PAYLOAD
    finally:
        httpd.shutdown()
        httpd.server_close()
