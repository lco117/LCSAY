"""把一个已公开的 GitHub Release 原样同步到 CNB（国内下载镜像）。

    python scripts/mirror_cnb.py --tag v1.7.0 --dir dl --notes notes.md --latest

`--dir` 里是从 GitHub Release 下载的全部附件。先按 SHA256SUMS.txt 核对，再上传，
最后不带令牌把每个文件下载一遍再核对。令牌从环境变量 CNB_TOKEN 读，要有 repo-release 写权限。
`--check-only` 只核对本地文件，不联网、不需要令牌。

上传完之前，CNB 上的版本先标成「预发布」，所以「最新版本」不会指向缺文件的版本。
重复运行是安全的：同名附件会被覆盖。只用标准库，CI 里不用装依赖。
接口说明：https://api.cnb.cool/swagger.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

API = "https://api.cnb.cool"
WEB = "https://cnb.cool"
SUMS = "SHA256SUMS.txt"
SIG = SUMS + ".sig"
TRIES = 3
T = TypeVar("T")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def check_files(folder: Path, tag: str) -> list[Path]:
    """核对附件齐全、版本一致、校验和对得上；返回要上传的文件，校验和与签名排最后。"""
    text = (folder / SUMS).read_text(encoding="utf-8-sig")
    if not (folder / SIG).is_file():
        raise SystemExit(f"缺 {SIG}：没有签名的版本不同步")
    version = tag.removeprefix("v")
    if f"# lcsay-version: {version}" not in [line.strip() for line in text.splitlines()]:
        raise SystemExit(f"{SUMS} 里的版本和 {tag} 对不上")
    want: dict[str, str] = {}
    for line in text.splitlines():
        if line.strip() and not line.startswith("#"):
            digest, name = line.split(maxsplit=1)
            want[name.strip().lstrip("*")] = digest.lower()
    packages = sorted(p for p in folder.iterdir() if p.is_file() and p.name not in (SUMS, SIG))
    if {p.name for p in packages} != set(want):
        raise SystemExit(f"附件和 {SUMS} 列的不一致：{[p.name for p in packages]} ≠ {sorted(want)}")
    for path in packages:
        if sha256(path) != want[path.name]:
            raise SystemExit(f"{path.name} 的校验和对不上")
        print(f"核对通过 {path.name}")
    return [*packages, folder / SUMS, folder / SIG]


def retry(what: str, action: Callable[[], T]) -> T:
    """网络错误和 5xx 重试；4xx 是我们自己的问题，直接抛出。"""
    for attempt in range(1, TRIES + 1):
        try:
            return action()
        except OSError as exc:
            if isinstance(exc, urllib.error.HTTPError) and exc.code < 500:
                raise
            if attempt == TRIES:
                raise
            print(f"{what} 失败（{exc}），重试 {attempt}/{TRIES - 1}")
            time.sleep(5 * attempt)
    raise AssertionError("unreachable")


class Cnb:
    def __init__(self, repo: str, token: str) -> None:
        self.base = f"{API}/{repo}/-/releases"
        self.token = token

    def call(self, method: str, url: str, body: dict[str, Any] | None = None) -> Any:
        # 令牌只发给 CNB 的接口域名
        if not url.startswith(API + "/"):
            raise SystemExit(f"意外的接口地址：{urllib.parse.urlsplit(url).netloc}")
        request = urllib.request.Request(
            url, method=method, data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self.token}",
                     "Accept": "application/vnd.cnb.api+json",
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=60) as response:
            data = response.read()
        return json.loads(data) if data.strip() else None

    def find(self, tag: str) -> dict[str, Any] | None:
        try:
            found = self.call("GET", f"{self.base}/tags/{urllib.parse.quote(tag)}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        return dict(found)

    def upload(self, release_id: str, path: Path) -> None:
        size = path.stat().st_size
        ticket = self.call("POST", f"{self.base}/{release_id}/asset-upload-url",
                           {"asset_name": path.name, "size": size, "overwrite": True, "ttl": 0})
        with path.open("rb") as f:
            put = urllib.request.Request(
                ticket["upload_url"], method="PUT", data=f,
                headers={"Content-Length": str(size),
                         "Content-Type": "application/octet-stream"})
            with urllib.request.urlopen(put, timeout=600):
                pass
        self.call("POST", urllib.parse.urljoin(API, ticket["verify_url"]))


def verify_public(repo: str, tag: str, path: Path) -> None:
    """像普通用户一样不带令牌下载，内容必须和本地一致。"""
    url = f"{WEB}/{repo}/-/releases/download/{urllib.parse.quote(tag)}/{path.name}"
    digest = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=120) as response:
        while chunk := response.read(1 << 20):
            digest.update(chunk)
    if digest.hexdigest() != sha256(path):
        raise SystemExit(f"从 CNB 下载的 {path.name} 和 GitHub 上的不一样")
    print(f"公开下载核对通过 {url}")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--repo", default="lco117/LCSAY")
    parser.add_argument("--notes", type=Path, help="更新说明（Markdown）")
    parser.add_argument("--latest", action="store_true", help="标成 CNB 上的最新版本")
    parser.add_argument("--check-only", action="store_true", help="只核对本地文件")
    args = parser.parse_args()

    files = check_files(args.dir, args.tag)
    if args.check_only:
        return
    token = os.environ.get("CNB_TOKEN", "").strip()
    if not token:
        raise SystemExit("没有 CNB_TOKEN")

    cnb = Cnb(args.repo, token)
    title = f"LCSAY {args.tag.removeprefix('v')}"
    body = args.notes.read_text(encoding="utf-8") if args.notes else ""
    release = retry("查询版本", lambda: cnb.find(args.tag))
    if release is None:
        release = cnb.call("POST", cnb.base, {
            "tag_name": args.tag, "target_commitish": "main", "name": title, "body": body,
            "draft": False, "prerelease": True, "make_latest": "false"})
    release_id = str(release["id"])
    for path in files:
        retry(f"上传 {path.name}", lambda path=path: cnb.upload(release_id, path))  # type: ignore[misc]
        print(f"已上传 {path.name}")
    for path in files:
        retry(f"下载 {path.name}", lambda path=path: verify_public(args.repo, args.tag, path))  # type: ignore[misc]
    cnb.call("PATCH", f"{cnb.base}/{release_id}", {
        "name": title, "body": body, "prerelease": False,
        "make_latest": "true" if args.latest else "false"})
    print(f"完成：{WEB}/{args.repo}/-/releases/tag/{args.tag}")


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as exc:
        # 上传地址带临时签名，只打印域名
        host = urllib.parse.urlsplit(exc.url or "").netloc
        detail = exc.read(500).decode("utf-8", "replace")
        raise SystemExit(f"CNB 返回 {exc.code}（{host}）：{detail}") from None
