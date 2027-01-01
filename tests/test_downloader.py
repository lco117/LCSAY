"""downloader.py：钉死大小与 sha256、读取上限、续传、重定向、zip 安全检查。"""

from __future__ import annotations

import hashlib
import io
import sys
import tarfile
import threading
import urllib.error
import urllib.request
import zipfile

import pytest

from lcsay import downloader
from lcsay.downloader import (
    UnsafeArchive,
    _HttpsOnlyRedirect,
    download_file,
    safe_extract,
    validate_zip,
)
from lcsay.models import DownloadCanceled

DATA = bytes(range(256)) * 40            # 10240 字节
SHA = hashlib.sha256(DATA).hexdigest()


class FakeResponse:
    def __init__(self, data: bytes, *, status: int = 200, length: int | None = None):
        self._data, self._pos = data, 0
        self.status = status
        self.headers = {"Content-Length": str(len(data) if length is None else length)}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self, n: int = -1) -> bytes:
        chunk = self._data[self._pos:] if n < 0 else self._data[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk


@pytest.fixture
def served(monkeypatch):
    """按 URL 返回预设响应；记录请求头（看 Range）。"""
    table: dict[str, object] = {}
    seen: list[tuple[str, dict]] = []

    def fake_open(request, timeout):
        seen.append((request.full_url, dict(request.headers)))
        value = table[request.full_url]
        if isinstance(value, Exception):
            raise value
        return value() if callable(value) else value

    monkeypatch.setattr(downloader, "_open", fake_open)
    return table, seen


def test_downloads_and_renames_only_when_size_and_hash_match(tmp_path, served):
    table, _ = served
    table["https://a/x"] = FakeResponse(DATA)
    target = tmp_path / "m.bin"
    reported = []
    out = download_file(["https://a/x"], target, size=len(DATA), sha256=SHA,
                        progress=lambda done, total: reported.append((done, total)))
    assert out == target and target.read_bytes() == DATA
    assert not target.with_suffix(".bin.part").exists()
    assert reported[-1] == (len(DATA), len(DATA))


def test_wrong_hash_is_rejected_then_next_route_is_tried(tmp_path, served):
    table, _ = served
    table["https://bad/x"] = FakeResponse(b"\x00" * len(DATA))       # 大小对、内容被换
    table["https://good/x"] = FakeResponse(DATA)
    target = tmp_path / "m.bin"
    download_file(["https://bad/x", "https://good/x"], target, size=len(DATA), sha256=SHA)
    assert target.read_bytes() == DATA


def test_all_routes_bad_raises_and_leaves_no_files(tmp_path, served):
    table, _ = served
    table["https://bad/x"] = FakeResponse(b"\x00" * len(DATA))
    target = tmp_path / "m.bin"
    with pytest.raises(OSError, match="sha256 不符"):
        download_file(["https://bad/x"], target, size=len(DATA), sha256=SHA)
    assert not target.exists() and not target.with_suffix(".bin.part").exists()


def test_stream_longer_than_declared_is_cut_off_not_written_to_disk(tmp_path, served):
    """endless data：对方一直喂，超过声明就停，磁盘上不留超量内容。"""
    table, _ = served
    table["https://evil/x"] = FakeResponse(DATA + b"A" * (4 * 1024 * 1024), length=0)
    target = tmp_path / "m.bin"
    with pytest.raises(OSError, match="超过"):
        download_file(["https://evil/x"], target, size=len(DATA), sha256=SHA)
    assert not target.exists() and not target.with_suffix(".bin.part").exists()


def test_declared_content_length_over_size_is_refused_before_reading(tmp_path, served):
    table, _ = served
    table["https://evil/x"] = FakeResponse(DATA, length=len(DATA) + 1)
    with pytest.raises(OSError, match="声称"):
        download_file(["https://evil/x"], tmp_path / "m.bin", size=len(DATA), sha256=SHA)


def test_truncated_download_is_incomplete(tmp_path, served):
    table, _ = served
    table["https://a/x"] = FakeResponse(DATA[:5000], length=len(DATA))
    with pytest.raises(OSError, match="不完整"):
        download_file(["https://a/x"], tmp_path / "m.bin", size=len(DATA), sha256=SHA)


def test_resume_sends_range_and_completes_from_partial(tmp_path, served):
    table, seen = served
    target = tmp_path / "m.bin"
    target.with_suffix(".bin.part").write_bytes(DATA[:4000])
    table["https://a/x"] = FakeResponse(DATA[4000:], status=206)
    download_file(["https://a/x"], target, size=len(DATA), sha256=SHA)
    assert target.read_bytes() == DATA
    assert seen[0][1].get("Range") == "bytes=4000-"


def test_server_ignoring_range_restarts_instead_of_appending(tmp_path, served):
    table, _ = served
    target = tmp_path / "m.bin"
    target.with_suffix(".bin.part").write_bytes(DATA[:4000])
    table["https://a/x"] = FakeResponse(DATA, status=200)           # 不认 Range，整包重发
    download_file(["https://a/x"], target, size=len(DATA), sha256=SHA)
    assert target.read_bytes() == DATA                              # 不是 4000 + 10240


def test_complete_part_from_previous_run_is_verified_without_request(tmp_path, served):
    _table, seen = served
    target = tmp_path / "m.bin"
    target.with_suffix(".bin.part").write_bytes(DATA)               # 上次下完没来得及改名
    download_file(["https://a/x"], target, size=len(DATA), sha256=SHA)
    assert target.read_bytes() == DATA and seen == []               # 没发请求（发了会 416）


def test_oversized_leftover_part_is_discarded(tmp_path, served):
    table, _ = served
    target = tmp_path / "m.bin"
    target.with_suffix(".bin.part").write_bytes(DATA + b"junk")
    table["https://a/x"] = FakeResponse(DATA)
    download_file(["https://a/x"], target, size=len(DATA), sha256=SHA)
    assert target.read_bytes() == DATA


def test_cancel_is_not_swallowed_by_route_fallback_and_keeps_partial(tmp_path, served):
    table, seen = served
    event = threading.Event()

    class CancelMidway(FakeResponse):
        def read(self, n=-1):
            event.set()                    # 读了第一块就被点了取消
            return super().read(1000)

    table["https://a/x"] = CancelMidway(DATA)
    table["https://b/x"] = FakeResponse(DATA)
    target = tmp_path / "m.bin"
    with pytest.raises(DownloadCanceled):
        download_file(["https://a/x", "https://b/x"], target, size=len(DATA), sha256=SHA,
                      cancel=event)
    assert not target.exists()
    assert target.with_suffix(".bin.part").exists()                 # 半截留着供续传
    assert [url for url, _ in seen] == ["https://a/x"]              # 没去试第二条线路


def test_http_error_falls_through_to_next_route(tmp_path, served):
    table, _ = served
    table["https://a/x"] = urllib.error.HTTPError("https://a/x", 503, "no", {}, None)
    table["https://b/x"] = FakeResponse(DATA)
    download_file(["https://a/x", "https://b/x"], tmp_path / "m.bin", size=len(DATA), sha256=SHA)
    assert (tmp_path / "m.bin").read_bytes() == DATA


def test_requires_pinned_size_and_hash(tmp_path):
    with pytest.raises(ValueError):
        download_file(["https://a/x"], tmp_path / "m.bin", size=0, sha256=SHA)
    with pytest.raises(ValueError):
        download_file(["https://a/x"], tmp_path / "m.bin", size=10, sha256="")


# ---------------------------------------------------------------- 重定向
def _redirect(source, target, **headers):
    request = urllib.request.Request(source, headers=headers)
    return _HttpsOnlyRedirect().redirect_request(request, None, 302, "Found", {}, target)


def test_redirect_to_http_is_refused():
    with pytest.raises(OSError, match="非 https"):
        _redirect("https://modelscope.cn/a", "http://cdn.example.com/a")


def test_redirect_to_other_host_drops_credentials():
    new = _redirect("https://api.github.com/a", "https://cdn.example.com/a",
                    Authorization="Bearer secret", Accept="x")
    assert new is not None and not new.has_header("Authorization")
    assert new.get_header("Accept") == "x"


# ---------------------------------------------------------------- zip
def _zip(tmp_path, entries: dict[str, bytes], name="a.zip"):
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as archive:
        for entry, data in entries.items():
            archive.writestr(entry, data)
    return path


@pytest.mark.parametrize("bad", ["../evil.exe", "a/../../evil.exe", "/abs.exe",
                                 "C:/Windows/x.dll", "..\\evil.exe", "\\\\srv\\share\\x"])
def test_zip_slip_member_names_are_rejected(tmp_path, bad):
    path = _zip(tmp_path, {"ok.txt": b"1", bad: b"x"})
    with pytest.raises(UnsafeArchive):
        validate_zip(path, max_total_bytes=1 << 20)
    with pytest.raises(UnsafeArchive):
        safe_extract(path, tmp_path / "out", max_total_bytes=1 << 20)
    assert not (tmp_path / "out" / "ok.txt").exists()           # 整体拒绝，一个文件都没写


def test_zip_bomb_and_entry_limits(tmp_path):
    path = _zip(tmp_path, {"big.bin": b"\x00" * 200_000})
    with pytest.raises(UnsafeArchive, match="上限"):
        validate_zip(path, max_total_bytes=100_000)
    many = _zip(tmp_path, {f"f{i}": b"" for i in range(30)}, name="many.zip")
    with pytest.raises(UnsafeArchive, match="条目过多"):
        validate_zip(many, max_total_bytes=1 << 20, max_entries=10)


def test_not_a_zip_is_unsafe_archive(tmp_path):
    bogus = tmp_path / "x.zip"
    bogus.write_bytes(b"nope")
    with pytest.raises(UnsafeArchive):
        validate_zip(bogus, max_total_bytes=10)


def test_safe_extract_extracts_normal_archive(tmp_path):
    path = _zip(tmp_path, {"llama/llama-server.exe": b"MZ", "llama/ggml.dll": b"d"})
    safe_extract(path, tmp_path / "out", max_total_bytes=1 << 20)
    assert (tmp_path / "out" / "llama" / "llama-server.exe").read_bytes() == b"MZ"


def _tar(tmp_path, *members: tuple[str, bytes, str]):
    """members：(名字, 内容, 软链接指向；不是链接就给空串)"""
    path = tmp_path / "a.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for name, data, link in members:
            info = tarfile.TarInfo(name)
            info.mode, info.size = 0o755, len(data)
            if link:
                info.type, info.linkname = tarfile.SYMTYPE, link
            archive.addfile(info, io.BytesIO(data))
    return path


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 上建软链接要管理员权限")
def test_safe_extract_tar_keeps_links_and_executable_bit(tmp_path):
    path = _tar(tmp_path, ("b/libx.so", b"", "libx.so.1"), ("b/libx.so.1", b"so", ""),
                ("b/server", b"run", ""))
    safe_extract(path, tmp_path / "out", max_total_bytes=1 << 20)
    assert (tmp_path / "out/b/libx.so").read_bytes() == b"so"
    assert (tmp_path / "out/b/server").stat().st_mode & 0o100


@pytest.mark.parametrize("bad", [
    ("../evil", b"x", ""), ("/abs", b"x", ""), ("b/out", b"", "../../evil"), ("b/abs", b"", "/etc"),
])
def test_safe_extract_tar_refuses_escapes_and_writes_nothing(tmp_path, bad):
    path = _tar(tmp_path, ("b/good", b"ok", ""), bad)
    with pytest.raises(UnsafeArchive):
        safe_extract(path, tmp_path / "out", max_total_bytes=1 << 20)
    assert not (tmp_path / "out" / "b").exists() and not (tmp_path / "evil").exists()


def test_safe_extract_tar_limits_and_broken_file(tmp_path):
    path = _tar(tmp_path, *[(f"f{i}", b"\0" * 5000, "") for i in range(20)])
    with pytest.raises(UnsafeArchive, match="超过"):
        safe_extract(path, tmp_path / "out", max_total_bytes=50_000)
    with pytest.raises(UnsafeArchive, match="条目过多"):
        safe_extract(path, tmp_path / "out", max_total_bytes=1 << 20, max_entries=10)
    path.write_bytes(b"nope")
    with pytest.raises(UnsafeArchive):
        safe_extract(path, tmp_path / "out", max_total_bytes=1 << 20)
