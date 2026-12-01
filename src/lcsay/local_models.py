"""本地翻译模型与推理运行时的下载。

模型：`IndexTeam/Index-Translate-2B-GGUF`（魔搭官方仓，Apache-2.0，已核实）。
三个档位对应三个量化文件，界面只暴露三档（小 / 标准 / 高）：

| 档 | 文件 | 字节 | 十进制 | 显存估算 |
|---|---|---|---|---|
| 小 | Q3_K_M | 1,127,802,368 | 1.13 GB | 约 1.4 GiB |
| 标准 | Q4_K_M | 1,312,164,352 | 1.31 GB | 约 1.7 GiB |
| 高 | Q5_K_M | 1,454,787,072 | 1.45 GB | 约 1.9 GiB |

运行时：llama.cpp 的 Windows 发布包（不随安装包分发）。用户点了才下：
优先 Vulkan 版（显卡加速，2B 模型一句约 0.3 秒），没有可用资产时退回 CPU 版。

为什么不自带运行时：它约 25~40 MB 且版本必须与模型架构匹配（Index-Translate-2B 是
混合注意力结构，旧版运行时不认识），"程序自己下载的固定版本"比"用户随便装一个"可靠得多。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

from . import __version__
from .models import DownloadCanceled
from .paths import models_dir
from .update import DEFAULT_MIRRORS

log = logging.getLogger("local_models")

MODEL_REPO = "IndexTeam/Index-Translate-2B-GGUF"
MODELSCOPE_API = "https://modelscope.cn/api/v1/models/{repo}/repo?Revision=master&FilePath={path}"

#: 三档量化（键与 settings.LOCAL_QUANTS 一致）
QUANT_FILES = {
    "small": ("Index-Translate-2B.Q3_K_M.gguf", 1_127_802_368),
    "standard": ("Index-Translate-2B.Q4_K_M.gguf", 1_312_164_352),
    "high": ("Index-Translate-2B.Q5_K_M.gguf", 1_454_787_072),
}

RUNTIME_API = "https://api.github.com/repos/ggml-org/llama.cpp/releases"
#: 优先顺序：显卡版在前，纯处理器版兜底。
RUNTIME_ORDER = ("win-vulkan-x64", "win-cpu-x64")
RUNTIME_PIN_ENV = "LCSAY_LLAMA_TAG"      # 临时指定某个 tag（排查用）
#: GitHub 直连在国内经常被掐断（实测下到一半 IncompleteRead）。这里支持前缀式镜像：
#: 设成 "https://你的代理/" 就会请求 你的代理/https://github.com/...。
#: 不内置任何第三方加速站：域名随时会挂，把用户的下载绑死在上面更糟。
GITHUB_MIRROR_ENV = "LCSAY_GITHUB_MIRROR"
#: 内置回退前缀。GitHub 的 releases 下载在国内实测大面积超时（API 能通、下载不通），
#: 这几个前缀只作为**直连失败之后**的兜底；设 LCSAY_GITHUB_MIRROR 可以改成自己的，
#: 设成 "none" 可以完全关掉内置回退。
GITHUB_FALLBACKS = DEFAULT_MIRRORS     # 与 update.py 共用同一张线路表，避免两处漂移
USER_AGENT = f"LCSAY/{__version__} (+https://github.com/lco117/LCSAY)"


def model_dir() -> Path:
    path = Path(models_dir()) / "local"
    path.mkdir(parents=True, exist_ok=True)
    return path


def model_path(quant: str) -> Path:
    name, _size = QUANT_FILES.get(quant, QUANT_FILES["standard"])
    return model_dir() / name


def model_status(quant: str = "standard") -> dict:
    name, size = QUANT_FILES.get(quant, QUANT_FILES["standard"])
    target = model_dir() / name
    have = target.stat().st_size if target.is_file() else 0
    return {"quant": quant, "file": name, "bytes": size, "present": have,
            "installed": have >= size * 0.995, "path": str(target)}


def github_routes(url: str) -> list[str]:
    """GitHub 直链的候选线路：镜像前缀优先，直连垫底。

    设 ``LCSAY_GITHUB_MIRROR`` 可换成自己的代理（``"none"`` 关掉内置回退）；
    非 GitHub 域名（魔搭等）原样返回，不受影响。
    """
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    github = ("github.com", "objects.githubusercontent.com",
              "release-assets.githubusercontent.com")
    if not any(host == item or host.endswith("." + item) for item in github):
        return [url]
    raw = (os.environ.get(GITHUB_MIRROR_ENV) or "").strip()
    if raw.lower() in ("none", "off", "direct", "0"):
        prefixes: list[str] = []
    else:
        prefixes = [raw] if raw else list(GITHUB_FALLBACKS)
    prefixes = [item if item.endswith("/") else item + "/"
                for item in prefixes if item.startswith("https://")]
    return [item + url for item in prefixes] + [url]


def _download(url: str, target: Path, size: int,
              progress: Callable[[int, int], None] | None = None,
              timeout: float = 60.0, headers: dict | None = None,
              cancel: threading.Event | None = None) -> Path:
    """按线路表下载；一条线路失败就丢掉 .part 换下一条。

    `cancel` 与「线路坏了」严格分开：中断直接往上抛 `DownloadCanceled`
    （RuntimeError，不是 OSError），不会被这里的换线路逻辑吞掉。
    """
    last_error: Exception | None = None
    for candidate in github_routes(url):
        if cancel is not None and cancel.is_set():
            raise DownloadCanceled(f"已中断：{target.name}")
        try:
            return _download_one(candidate, target, size, progress=progress,
                                 timeout=timeout, headers=headers, cancel=cancel)
        except (urllib.error.URLError, OSError) as exc:
            last_error = exc
            log.info("下载线路失败（%s）：%s", candidate.split("/")[2], exc)
            part = target.with_suffix(target.suffix + ".part")
            try:
                part.unlink()          # 不同出口的半截包不拼
            except OSError:
                pass
    raise last_error if last_error else OSError("没有可用线路")


def _download_one(url: str, target: Path, size: int,
                  progress: Callable[[int, int], None] | None = None,
                  timeout: float = 60.0, headers: dict | None = None,
                  cancel: threading.Event | None = None) -> Path:
    """带断点续传的单文件下载（先落 .part，校验大小后改名）。"""
    part = target.with_suffix(target.suffix + ".part")
    offset = part.stat().st_size if part.is_file() else 0
    request_headers = {"User-Agent": USER_AGENT}
    request_headers.update(headers or {})
    if offset:
        request_headers["Range"] = f"bytes={offset}-"
    request = urllib.request.Request(url, headers=request_headers)
    with urllib.request.urlopen(request, timeout=timeout) as response, \
            open(part, "ab" if offset else "wb") as handle:
        while True:
            if cancel is not None and cancel.is_set():
                raise DownloadCanceled(f"已中断：{target.name}")
            chunk = response.read(512 * 1024)
            if not chunk:
                break
            handle.write(chunk)
            offset += len(chunk)
            if progress is not None:
                progress(offset, size)
    if size and part.stat().st_size < size * 0.995:
        raise OSError(f"下载不完整（{part.stat().st_size}/{size} 字节）：{target.name}")
    os.replace(part, target)
    return target


def download_model(quant: str = "standard",
                   progress: Callable[[int, int], None] | None = None,
                   cancel: threading.Event | None = None) -> dict:
    info = model_status(quant)
    if info["installed"]:
        return {"ok": True, "cached": True, **info}
    name, size = QUANT_FILES.get(quant, QUANT_FILES["standard"])
    url = MODELSCOPE_API.format(repo=urllib.parse.quote(MODEL_REPO),
                                path=urllib.parse.quote(name))
    log.info("下载本地翻译模型 %s（%d 字节）", name, size)
    _download(url, model_path(quant), size, progress=progress, timeout=180.0,
              cancel=cancel)
    return {"ok": True, "cached": False, **model_status(quant)}


# ---------- 推理运行时 ----------
def runtime_root() -> Path:
    path = Path(models_dir()) / "runtime"
    path.mkdir(parents=True, exist_ok=True)
    return path


def runtime_exe() -> Path | None:
    """已安装的 llama-server.exe；没有就返回 None。"""
    for candidate in sorted(runtime_root().glob("llama-*/llama-server.exe")):
        if candidate.is_file():
            return candidate
    return None


def runtime_status() -> dict:
    exe = runtime_exe()
    return {"installed": exe is not None, "exe": str(exe) if exe else "",
            "root": str(runtime_root())}


def _pick_asset() -> dict:
    """找一个 Windows 发布包。返回 {tag, name, url, size}。"""
    tag_override = (os.environ.get(RUNTIME_PIN_ENV) or "").strip()
    if tag_override:
        url = f"{RUNTIME_API}/tags/{tag_override}"
        with urllib.request.urlopen(
                urllib.request.Request(url, headers={"User-Agent": USER_AGENT}),
                timeout=30) as response:
            releases = [json.loads(response.read().decode("utf-8"))]
    else:
        with urllib.request.urlopen(
                urllib.request.Request(f"{RUNTIME_API}?per_page=5",
                                       headers={"User-Agent": USER_AGENT}),
                timeout=30) as response:
            releases = json.loads(response.read().decode("utf-8"))
    for release in releases:
        assets = release.get("assets") or []
        names = {asset["name"]: asset for asset in assets}
        for key in RUNTIME_ORDER:
            for name, asset in names.items():
                if key in name and name.endswith(".zip"):
                    return {"tag": release.get("tag_name", ""), "name": name,
                            "url": asset["browser_download_url"],
                            "size": int(asset.get("size") or 0)}
    raise RuntimeError("llama.cpp 的发布里没有找到 Windows 包（网络或上游改名）")


def ensure_runtime(progress: Callable[[int, int], None] | None = None,
                   cancel: threading.Event | None = None) -> dict:
    """下载并解压运行时。已装过就直接返回。"""
    existing = runtime_exe()
    if existing is not None:
        return {"ok": True, "cached": True, "exe": str(existing)}
    asset = _pick_asset()
    tag = asset["tag"] or "latest"
    target_dir = runtime_root() / f"llama-{tag}"
    target_dir.mkdir(parents=True, exist_ok=True)
    archive = target_dir / asset["name"]
    log.info("下载推理运行时 %s（%d 字节）", asset["name"], asset["size"])
    _download(asset["url"], archive, asset["size"], progress=progress, timeout=180.0,
              cancel=cancel)
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(target_dir)
    try:
        archive.unlink()
    except OSError:
        pass
    exe = runtime_exe()
    if exe is None:
        raise RuntimeError("运行时解压后没找到 llama-server.exe")
    return {"ok": True, "cached": False, "tag": tag, "exe": str(exe)}
