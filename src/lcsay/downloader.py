"""通用的「钉死哈希」下载器 + zip 安全检查。

本地翻译模型、llama.cpp 运行时、OCR 模型原来各写了一份下载循环，而且都只检查
「文件大小够不够 99.5%」：被替换成别的内容、被截断到恰好够大、被喂了无穷数据，都能混过去。
下载下来的 llama-server.exe 还会被直接运行，所以这里一次把三件事补齐：

1. **钉死大小与 sha256**：下完整个文件必须 `大小 == size` 且 `sha256 == 钉值`，才改名成正式文件；
   不符就丢掉半截包、换下一条线路（不同出口的半截包不拼），全不符则抛 `OSError`。
2. **读取有硬上限**：流超过声明大小就中止，不会把磁盘写满（endless data）。
3. **重定向只许 https，且不带凭据去别的主机**：哈希已经钉死，主机名不是信任锚，
   但降级到明文、把 `Authorization` 带出去都没有理由。

同一个模块里还放了 `validate_zip` / `safe_extract`：解压前检查条目路径（Zip Slip）、
条目数与解压后总大小（zip bomb），不合格整个拒绝，一个文件都不写。

中断（`cancel`）与「线路坏了」严格分开：`DownloadCanceled` 是 RuntimeError，不会被换线路逻辑吞掉，
且半截 `.part` 留在盘上供下次续传。
"""

from __future__ import annotations

import logging
import os
import tarfile
import threading
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlparse

from .models import DownloadCanceled, sha256_of, ua_headers

log = logging.getLogger("downloader")

CHUNK = 512 * 1024
#: 换主机时必须丢掉的请求头
_CREDENTIAL_HEADERS = ("Authorization", "Proxy-Authorization", "Cookie")

Progress = Callable[[int, int], None]


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """只跟随 https 重定向；跨主机时丢掉凭据类请求头。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise OSError(f"拒绝重定向到非 https 地址：{newurl}")
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            old_host = (urlparse(req.full_url).hostname or "").lower()
            if old_host != (urlparse(newurl).hostname or "").lower():
                for name in _CREDENTIAL_HEADERS:
                    new.remove_header(name)
        return new


def _open(request: urllib.request.Request, timeout: float):
    """发请求（独立成函数，测试里替换它就不用碰网络）。"""
    return urllib.request.build_opener(_HttpsOnlyRedirect()).open(request, timeout=timeout)


def download_file(urls: Sequence[str], target: Path, *, size: int, sha256: str,
                  progress: Progress | None = None, cancel: threading.Event | None = None,
                  timeout: float = 60.0, headers: dict | None = None) -> Path:
    """按线路表依次下载 `target`；大小与 sha256 都必须对上才落盘。

    `size`、`sha256` 都是必填的钉值：没有钉值的下载不该走这个函数。
    线路失败（网络错误、超量、不完整、哈希不符）换下一条；`cancel` 被 set 抛 `DownloadCanceled`。
    """
    expected = (sha256 or "").strip().lower()
    if size <= 0 or len(expected) != 64:
        raise ValueError("download_file 需要钉死的 size 与 64 位 sha256")
    part = target.with_suffix(target.suffix + ".part")
    last_error: Exception | None = None

    for url in urls:
        if cancel is not None and cancel.is_set():
            raise DownloadCanceled(f"已中断：{target.name}")
        try:
            return _fetch_one(url, target, part, size, expected, progress, cancel,
                              timeout, headers)
        except DownloadCanceled:
            raise                                  # 半截 .part 留着，下次接着下
        except (urllib.error.URLError, OSError) as exc:
            last_error = exc
            log.info("下载线路失败（%s）：%s", urlparse(url).hostname, exc)
            _unlink(part)                          # 不同出口的半截包不拼
    raise last_error if last_error else OSError("没有可用线路")


def _fetch_one(url: str, target: Path, part: Path, size: int, expected: str,
               progress: Progress | None, cancel: threading.Event | None,
               timeout: float, headers: dict | None) -> Path:
    offset = part.stat().st_size if part.is_file() else 0
    if offset > size:                              # 比声明的还大：一定是别的东西，重来
        _unlink(part)
        offset = 0
    if offset < size:                              # == size：上次下完了没来得及改名，直接验哈希
        request_headers = ua_headers()
        request_headers.update(headers or {})
        if offset:
            request_headers["Range"] = f"bytes={offset}-"
        request = urllib.request.Request(url, headers=request_headers)
        with _open(request, timeout) as response:
            if offset and getattr(response, "status", 200) != 206:
                offset = 0                         # 不认 Range：整个重来，别接在半截后面
            length = int(response.headers.get("Content-Length") or 0)
            if length and offset + length > size:
                raise OSError(f"线路声称 {offset + length} 字节，超过声明的 {size} 字节")
            with open(part, "ab" if offset else "wb") as handle:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise DownloadCanceled(f"已中断：{target.name}")
                    chunk = response.read(CHUNK)
                    if not chunk:
                        break
                    offset += len(chunk)
                    if offset > size:              # 流比声明的长：立刻停，不再往盘上写
                        raise OSError(f"下载量超过声明的 {size} 字节：中止这条线路")
                    handle.write(chunk)
                    if progress is not None:
                        progress(offset, size)

    if offset != size:
        raise OSError(f"下载不完整（{offset}/{size} 字节）：{target.name}")
    actual = sha256_of(part)
    if actual != expected:
        raise OSError(f"sha256 不符（期望 {expected[:12]}…，实际 {actual[:12]}…）：{target.name}")
    os.replace(part, target)
    return target


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


# ---------------------------------------------------------------- zip 安全
class UnsafeArchive(ValueError):
    """zip 里有不该存在的东西（路径穿越、条目过多、解压后过大）。"""


def validate_zip(path: Path, *, max_total_bytes: int, max_entries: int = 20000) -> None:
    """解压前检查整个 zip；任何一条不合格就整体拒绝（此时还没写任何文件）。

    - 路径：不许绝对路径、盘符、`..`、NUL（Zip Slip）；
    - 条目数与「解压后总大小」设上限（zip bomb：几 MB 的包解出几十 GB）。
    """
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise UnsafeArchive(f"不是有效的 zip：{exc}") from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > max_entries:
            raise UnsafeArchive(f"zip 条目过多（{len(infos)} > {max_entries}）")
        total = 0
        for info in infos:
            _check_member_name(info.filename)
            total += info.file_size
            if total > max_total_bytes:
                raise UnsafeArchive(
                    f"zip 解压后超过上限（{max_total_bytes} 字节）：疑似压缩炸弹")


def _check_member_name(name: str) -> None:
    if not name or "\x00" in name:
        raise UnsafeArchive(f"zip 内含非法条目名：{name!r}")
    normalized = name.replace("\\", "/")
    posix, windows = PurePosixPath(normalized), PureWindowsPath(name)
    if (normalized.startswith("/") or posix.is_absolute() or windows.is_absolute()
            or windows.drive or windows.root):
        raise UnsafeArchive(f"zip 内含绝对路径：{name}")
    if ".." in posix.parts or ".." in windows.parts:
        raise UnsafeArchive(f"zip 内含路径穿越：{name}")


def _extract_tar(path: Path, dest: Path, *, max_total_bytes: int, max_entries: int) -> None:
    """tar.gz（llama.cpp 的 Linux 包）：先整体校验再解压。

    里面有软链接（libllama.so -> libllama.so.1），指到 dest 外面的、设备文件之类由
    `data` 过滤器拒绝；它也保留可执行位。
    """
    try:
        with tarfile.open(path, "r:gz") as archive:
            members, total = [], 0
            for info in archive:                # 边读边数，不先把整个目录读进来
                members.append(info)
                total += info.size
                if len(members) > max_entries:
                    raise UnsafeArchive(f"压缩包条目过多（超过 {max_entries}）")
                if total > max_total_bytes:
                    raise UnsafeArchive(f"压缩包解开超过 {max_total_bytes} 字节")
                _check_member_name(info.name)
                tarfile.data_filter(info, str(dest))
            archive.extractall(dest, members=members, filter="data")
    except tarfile.TarError as exc:
        raise UnsafeArchive(f"压缩包不安全或已损坏：{exc}") from exc


def safe_extract(path: Path, dest: Path, *, max_total_bytes: int,
                 max_entries: int = 20000) -> None:
    """先整体校验再解压；解压后每个落点还要二次确认在 dest 之内。"""
    if path.name.endswith(".tar.gz"):
        _extract_tar(path, dest.resolve(), max_total_bytes=max_total_bytes,
                     max_entries=max_entries)
        return
    validate_zip(path, max_total_bytes=max_total_bytes, max_entries=max_entries)
    dest = dest.resolve()
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            landing = (dest / info.filename).resolve()
            if landing != dest and dest not in landing.parents:
                raise UnsafeArchive(f"zip 内含路径穿越：{info.filename}")
        archive.extractall(dest)
