"""更新器：取版本信息和下载安装包时各种线路失败。全部用假 opener，不联网、不真启动脚本。"""

from __future__ import annotations

import io
import json
import sys
import threading
import urllib.error
import zipfile

import pytest

from lcsay import update
from lcsay.settings import Settings
from lcsay.update import Asset, ReleaseInfo, UpdateError, Updater


class Reply(io.BytesIO):
    def __init__(self, data: bytes, status: int = 200, length: int | None = None):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Length": str(len(data) if length is None else length)}


def updater(monkeypatch, tmp_path, answers: list) -> Updater:
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    made = Updater(Settings(), current_version="1.0.0")

    class Opener:
        def open(self, _request, timeout=0):
            answer = answers.pop(0) if len(answers) > 1 else answers[0]
            if isinstance(answer, Exception):
                raise answer
            return answer() if callable(answer) else answer

    monkeypatch.setattr(made, "_opener", Opener)
    return made


def http_error(code: int):
    return urllib.error.HTTPError("https://github.com/x", code, "x", {}, None)


@pytest.mark.parametrize(("error", "needle"), [
    (http_error(404), "不存在"), (http_error(403), "403"),
    (urllib.error.URLError("down"), "连不上"), (TimeoutError("slow"), "连不上"),
])
def test_release_json_failures_are_explained(monkeypatch, tmp_path, error, needle):
    made = updater(monkeypatch, tmp_path, [error])
    with pytest.raises(UpdateError, match=needle):
        made._read_json(["https://github.com/a", "https://api.github.com/b"])


def info(size: int, api: str = "https://api.github.com/asset") -> ReleaseInfo:
    made = ReleaseInfo(tag="v2.0.0", version="v2.0.0", name="v2", notes="", published_at="",
                       html_url="", assets=[])
    made.zip_asset = Asset(name="LCSAY-2.0.0-win64.zip", size=size, api_url=api,
                           browser_url="https://github.com/o/r/releases/download/v2/x.zip",
                           digest="")
    return made


def test_download_walks_every_route(monkeypatch, tmp_path):
    body = b"z" * 100
    answers: list = [
        lambda: Reply(body, length=10_000),             # 声称超量
        lambda: Reply(body + body, length=0),           # 实际超量
        lambda: Reply(body[:10], length=10),            # 不完整
        http_error(416), urllib.error.URLError("down"),
        lambda: Reply(body),
    ]
    made = updater(monkeypatch, tmp_path, answers)
    monkeypatch.setattr(Updater, "mirrors", ["https://mirror.example/"] * 3)
    monkeypatch.setattr(made, "_prefixes", lambda: ("https://mirror.example/",))
    answers.insert(5, OSError("disk"))
    with pytest.raises(UpdateError):
        made.download(info(100), target_dir=tmp_path / "first")     # 五条线路各坏一种
    path = made.download(info(100), target_dir=tmp_path / "work")
    assert path.read_bytes()
    answers[:] = [urllib.error.URLError("down")]
    with pytest.raises(UpdateError, match="下载失败"):
        made.download(info(100), target_dir=tmp_path / "work2")
    cancel = threading.Event()
    cancel.set()
    answers[:] = [lambda: Reply(body)]
    with pytest.raises(UpdateError, match="取消"):
        made.download(info(100), cancel=cancel)
    empty = info(100)
    empty.zip_asset = None
    with pytest.raises(UpdateError):
        made.download(empty)


def test_small_assets_and_changelog(monkeypatch, tmp_path):
    answers: list = [urllib.error.URLError("down")]
    made = updater(monkeypatch, tmp_path, answers)
    assert made._fetch_asset_bytes(None) is None
    small = Asset(name="SHA256SUMS.txt", size=4, api_url="https://api.github.com/s",
                  browser_url="https://github.com/o/r/s", digest="")
    assert made._fetch_asset_bytes(small, tag="v2.0.0") is None
    release = info(100)
    release.sums_asset = release.sig_asset = small
    for reader in ("_fetch_sums", "_fetch_signature"):
        method = getattr(made, reader, None)
        if method:
            answers[:] = [lambda: Reply(b"\xff\xfe\xff\xfe")]
            assert method(release) is None


@pytest.mark.skipif(sys.platform != "win32", reason="自动更新只在 Windows 上跑")
def test_apply_launches_nothing_when_shell_fails(monkeypatch, tmp_path):
    made = updater(monkeypatch, tmp_path, [urllib.error.URLError("down")])
    package = tmp_path / "LCSAY-2.0.0-win64.zip"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("LCSAY.exe", b"MZ")
    launched: list = []

    def popen(args, **_kw):
        launched.append(args)
        if len(launched) > 1:
            raise OSError("no shell")

    monkeypatch.setattr(update.subprocess, "Popen", popen)
    done = made.apply(package, dest=tmp_path / "install")
    assert done["restart"] and launched
    with pytest.raises(UpdateError):
        made.apply(package, dest=tmp_path / "install")
    with pytest.raises(UpdateError):
        made.apply(package)                             # 源码运行：没有安装目录
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("other.txt", b"")
    with pytest.raises(UpdateError):
        made.apply(bad, dest=tmp_path / "install")


@pytest.mark.parametrize("draft", [True, False])
def test_test_channel_notices_when_no_draft_is_listed(monkeypatch, tmp_path, draft):
    """token 没有写权限时 GitHub 只是不列草稿：要能和「真的没有新版」分开。"""
    listing = [{"tag_name": "v1.0.0", "draft": draft}]
    made = updater(monkeypatch, tmp_path, [lambda: Reply(json.dumps(listing).encode())])
    s = made.settings()
    s.dev_unlocked = s.update_drafts = True
    s.update_token = "t"
    assert made.check(manual=True) is None
    assert made.no_drafts_listed is not draft
