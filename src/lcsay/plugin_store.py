"""官方插件目录：进插件页时抓最新清单，用户点「安装 / 更新」才装。

插件是在本进程里跑的代码，所以从网上来的东西必须过签名，和更新包同一套：

    plugins.json        清单（被签名）：每个插件的 id、名字、版本、zip 文件名、sha256、大小
    plugins.json.sig    分离签名（lcsay-sig-v2，Ed25519 + ML-DSA-87，两个都要过）
    <id>-<版本>.zip     插件本体（散列写在清单里，所以也被签名覆盖）

清单和 zip 放在官方插件仓库（lco117/lcsay-plugins）的 GitHub Release 里，经由更新用的
那几条线路（镜像优先、直连垫底）下载 —— 线路不用可信，签名对不上就一概不装。

被签的字节是清单原文；`format` 字段把它和更新包的 SHA256SUMS.txt 区分开，
免得拿一份合法的更新校验和冒充插件清单。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .downloader import UnsafeArchive, safe_extract
from .plugins import API_VERSION, needs_newer_app, read_manifest
from .update import (
    UpdateError,
    Updater,
    _read_capped,
    is_newer,
    verify_sums_signature,
)

log = logging.getLogger("plugin_store")

DEFAULT_REPO = "lco117/lcsay-plugins"
CATALOG_NAME = "plugins.json"
SIG_NAME = "plugins.json.sig"
CATALOG_FORMAT = "lcsay-plugins-v1"
MAX_CATALOG_BYTES = 256 * 1024
MAX_ZIP_BYTES = 16 * 1024 * 1024
MAX_UNPACKED_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 500
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,40}$")
_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.zip$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")

Fetch = Callable[[str, int], bytes]


class StoreError(RuntimeError):
    """取不到、验不过、装不上：消息直接给用户看。"""


@dataclass(frozen=True)
class Entry:
    id: str
    name: str
    version: str
    description: str
    file: str
    sha256: str
    size: int


def base_url(repo: str = DEFAULT_REPO) -> str:
    return f"https://github.com/{repo}/releases/latest/download/"


def parse_catalog(raw: bytes, sig_text: str) -> list[Entry]:
    """验签 → 解析清单。任何一步不对都抛 StoreError，不返回一半。"""
    try:
        verify_sums_signature(raw, sig_text)
    except UpdateError as exc:
        raise StoreError(f"插件清单的签名验不过：{exc}") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise StoreError("插件清单不是合法的 JSON") from None
    if not isinstance(data, dict) or data.get("format") != CATALOG_FORMAT:
        raise StoreError("插件清单的格式不认识")
    out: list[Entry] = []
    seen: set[str] = set()
    for item in data.get("plugins") or []:
        if not isinstance(item, dict) or item.get("api") != API_VERSION:
            continue                                    # 接口版本对不上的不列出
        if needs_newer_app(str(item.get("min_app") or "")):
            continue                                    # 要更新的 LCSAY：升级后自然会出现
        pid = str(item.get("id") or "")
        file = str(item.get("file") or "")
        digest = str(item.get("sha256") or "").lower()
        size = item.get("size")
        if (not _ID_RE.match(pid) or pid in seen or not _FILE_RE.match(file)
                or not _SHA_RE.match(digest) or not isinstance(size, int)
                or not 0 < size <= MAX_ZIP_BYTES):
            log.info("插件清单里有一项不合格，跳过：%r", item.get("id"))
            continue
        seen.add(pid)
        out.append(Entry(pid, str(item.get("name") or pid), str(item.get("version") or ""),
                         str(item.get("description") or ""), file, digest, size))
    return out


def status(entry: Entry, installed: dict[str, str]) -> str:
    """"new"（没装）| "update"（装的版本更旧）| "current"。"""
    have = installed.get(entry.id)
    if have is None:
        return "new"
    return "update" if is_newer(entry.version, have) else "current"


class Store:
    def __init__(self, root: Path, fetch: Fetch | None = None,
                 updater: Updater | None = None, repo: str = DEFAULT_REPO) -> None:
        self.root = Path(root)
        self._fetch = fetch or self._fetch_online
        self._updater = updater
        self._base = base_url(repo)

    # ---------- 下载 ----------
    def _fetch_online(self, name: str, cap: int) -> bytes:
        up = self._updater
        if up is None:
            raise StoreError("没有可用的下载线路")
        prefixes = up._prefixes()
        last = ""
        for url in up._routes(self._base + name):
            try:
                up._assert_allowed(url, prefixes)
                request = urllib.request.Request(
                    url, headers=up._headers("application/octet-stream", route_url=url))
                with up._opener().open(request, timeout=20) as resp:
                    return _read_capped(resp, cap, name)
            except (urllib.error.URLError, OSError, UpdateError) as exc:
                last = str(exc)
                log.info("取 %s 失败（%s）：%s", name, up._route_label(url), exc)
        raise StoreError(f"取不到 {name}：{last or '所有线路都失败'}")

    def catalog(self) -> list[Entry]:
        raw = self._fetch(CATALOG_NAME, MAX_CATALOG_BYTES)
        sig = self._fetch(SIG_NAME, 16 * 1024)
        try:
            return parse_catalog(raw, sig.decode("utf-8"))
        except UnicodeDecodeError:
            raise StoreError("插件清单的签名文件不是文本") from None

    # ---------- 本机已装 ----------
    def installed(self) -> dict[str, str]:
        out: dict[str, str] = {}
        if self.root.is_dir():
            for child in self.root.iterdir():
                if child.is_dir() and (child / "plugin.json").is_file():
                    m = read_manifest(child)
                    out[m.id] = m.version
        return out

    # ---------- 安装 ----------
    def install(self, entry: Entry) -> Path:
        """下载 → 对清单里的散列与大小 → 解压到临时目录 → 校验 plugin.json → 换进去。

        原来的 `config.json`（用户填的设置）原样保留；换失败时旧版本放回去。
        """
        data = self._fetch(entry.file, entry.size)
        if len(data) != entry.size or hashlib.sha256(data).hexdigest() != entry.sha256:
            raise StoreError("下载的插件和清单对不上（大小或散列不一致），没有安装")
        self.root.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=".incoming-", dir=self.root))
        try:
            zpath = work / "pkg.zip"
            zpath.write_bytes(data)
            fresh = work / entry.id
            try:
                safe_extract(zpath, fresh, max_total_bytes=MAX_UNPACKED_BYTES,
                             max_entries=MAX_ENTRIES)
            except UnsafeArchive as exc:
                raise StoreError(f"插件包不安全：{exc}") from None
            manifest = read_manifest(fresh)
            if manifest.error or manifest.id != entry.id or manifest.version != entry.version:
                raise StoreError("插件包里的 plugin.json 和清单对不上："
                                 + (manifest.error or f"{manifest.id} {manifest.version}"))
            return self._swap(fresh, self.root / entry.id)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def install_url(self, url: str, official_ids: set[str]) -> Path:
        """非官方：用户自己给的 zip 直链。没有签名可验，所以只做结构上的检查
        （https、大小上限、安全解压、plugin.json 合格、不冒用官方插件的 id），
        装好后是关着的，由用户在插件页自己打开。"""
        url = url.strip()
        if not url.lower().startswith("https://"):
            raise StoreError("只支持 https:// 开头的链接")
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "LCSAY-plugin-install"})
            with urllib.request.urlopen(request, timeout=20) as resp:
                data = _read_capped(resp, MAX_ZIP_BYTES, "插件包")
        except (urllib.error.URLError, OSError, UpdateError) as exc:
            raise StoreError(f"下载失败：{exc}") from None
        self.root.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=".incoming-", dir=self.root))
        try:
            zpath = work / "pkg.zip"
            zpath.write_bytes(data)
            fresh = work / "pkg"
            try:
                safe_extract(zpath, fresh, max_total_bytes=MAX_UNPACKED_BYTES,
                             max_entries=MAX_ENTRIES)
            except UnsafeArchive as exc:
                raise StoreError(f"插件包不安全：{exc}") from None
            sub = [p for p in fresh.iterdir()]
            if len(sub) == 1 and sub[0].is_dir() and not (fresh / "plugin.json").is_file():
                fresh = sub[0]                       # zip 里多包了一层文件夹
            manifest = read_manifest(fresh)
            if manifest.error:
                raise StoreError(f"插件包不能用：{manifest.error}")
            if not _ID_RE.match(manifest.id):
                raise StoreError("插件 id 不合规")
            if manifest.id in official_ids:
                raise StoreError(f"「{manifest.id}」是官方插件的名字，非官方插件不能用它")
            target = self.root / manifest.id
            if target.is_dir():
                raise StoreError(f"已经装过 {manifest.id}；要更新请先在插件文件夹里删掉旧的")
            final = work / manifest.id
            fresh.rename(final)
            return self._swap(final, target)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    @staticmethod
    def _swap(fresh: Path, target: Path) -> Path:
        old = target.with_name(target.name + ".old")
        shutil.rmtree(old, ignore_errors=True)
        had = target.is_dir()
        if had:
            keep = target / "config.json"
            if keep.is_file():
                shutil.copy2(keep, fresh / "config.json")
            target.rename(old)
        try:
            fresh.rename(target)
        except OSError as exc:
            if had:
                old.rename(target)
            raise StoreError(f"换进插件目录失败：{exc}") from None
        shutil.rmtree(old, ignore_errors=True)
        return target
