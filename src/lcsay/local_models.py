"""本地翻译模型与推理运行时的下载。

模型：`IndexTeam/Index-Translate-2B-GGUF`（魔搭官方仓，Apache-2.0，已核实）。
三个档位对应三个量化文件，界面只暴露三档（小 / 标准 / 高）：

| 档 | 文件 | 字节 | 十进制 | 显存估算 |
|---|---|---|---|---|
| 小 | Q3_K_M | 1,127,802,368 | 1.13 GB | 约 1.4 GiB |
| 标准 | Q4_K_M | 1,312,164,352 | 1.31 GB | 约 1.7 GiB |
| 高 | Q5_K_M | 1,454,787,072 | 1.45 GB | 约 1.9 GiB |

运行时：llama.cpp 的发布包（不随安装包分发）。用户点了才下：
优先 Vulkan 版（显卡加速，2B 模型一句约 0.3 秒）。

**版本与哈希都钉死在代码里**（`RUNTIME_TAG` / `RUNTIME_ASSETS`）：下载下来的是会被直接运行的
`llama-server`，不能再「问 GitHub 要最新版」然后信任它 —— 上游或代理被动手脚就等于任意代码执行。
想升级 llama.cpp：改 `RUNTIME_TAG`，并把新包的大小与 sha256（GitHub 资产的 `digest`）填进
`RUNTIME_ASSETS`；模型文件同理（`QUANT_FILES` / `QUANT_SHA256`）。

为什么不自带运行时：它约 25~40 MB 且版本必须与模型架构匹配（Index-Translate-2B 是
混合注意力结构，旧版运行时不认识），"程序自己下载的固定版本"比"用户随便装一个"可靠得多。
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import urllib.parse
from collections.abc import Callable
from pathlib import Path

from .downloader import download_file, safe_extract
from .models import DownloadCanceled  # noqa: F401  (界面层从这里取中断异常)
from .paths import model_home, models_dir, require_model_home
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

#: 各档模型的 sha256（魔搭文件清单给出，Q4_K_M 与本机实际文件逐字节核对过）
QUANT_SHA256 = {
    "small": "230306b90b65af599dd86a003b170824f694952ae1e8e7addacdababfc750de5",
    "standard": "044b313d29342bd3b2c77cbb64023ca0d209bd9b3247763f9d162767ef2d746a",
    "high": "2a869b5e374ff6121ee5191629fba8ff4a081951d56eec90d89771d7971465ee",
}

RUNTIME_REPO = "ggml-org/llama.cpp"
#: 钉死的运行时版本（升级流程见模块文档）。
RUNTIME_TAG = "b12855"
#: 值 = (文件名, 字节, sha256)：sha256 取自 GitHub 资产的 digest 字段，并已在本机真实下载核对。
#: 只钉了 Vulkan 版（和以前的默认选择一致）；要支持纯 CPU 包，先下载核对哈希再加进来。
RUNTIME_ASSET_KEY = "win-vulkan-x64" if sys.platform == "win32" else "ubuntu-vulkan-x64"
RUNTIME_ASSETS = {
    "win-vulkan-x64": ("llama-b12855-bin-win-vulkan-x64.zip", 39_403_968,
                       "914ede435f4d4ef96879e72812df13cd2d92398a53643aea3489fde8d8d76efc"),
    # 没装显卡的 Vulkan 驱动时它自己退回 CPU
    "ubuntu-vulkan-x64": ("llama-b12855-bin-ubuntu-vulkan-x64.tar.gz", 37_410_407,
                          "84086c3dd5695268ab633adbdcea3c93b46b13b0b7194c9d74631f6d911a270e"),
}
#: 在 runtime 目录里找程序：Linux 的包里多一层 llama-<版本>/
RUNTIME_EXE_GLOB = ("llama-*/llama-server.exe" if sys.platform == "win32"
                    else "llama-*/llama-*/llama-server")
#: 解压上限：运行时包解开约 100 MB 量级；留足余量，但挡得住 zip bomb。
RUNTIME_MAX_UNPACKED = 600 * 1024 * 1024
RUNTIME_MAX_ENTRIES = 2000
#: GitHub 直连在国内经常被掐断（实测下到一半 IncompleteRead）。这里支持前缀式镜像：
#: 设成 "https://你的代理/" 就会请求 你的代理/https://github.com/...。
#: 不内置任何第三方加速站：域名随时会挂，把用户的下载绑死在上面更糟。
GITHUB_MIRROR_ENV = "LCSAY_GITHUB_MIRROR"
#: 内置回退前缀。GitHub 的 releases 下载在国内实测大面积超时（API 能通、下载不通），
#: 这几个前缀只作为**直连失败之后**的兜底；设 LCSAY_GITHUB_MIRROR 可以改成自己的，
#: 设成 "none" 可以完全关掉内置回退。
GITHUB_FALLBACKS = DEFAULT_MIRRORS     # 与 update.py 共用同一张线路表，避免两处漂移


def model_dir() -> Path:
    return model_home("local", Path(models_dir()) / "local")


def model_path(quant: str) -> Path:
    name, _size = QUANT_FILES.get(quant, QUANT_FILES["standard"])
    return model_dir() / name


def model_status(quant: str = "standard") -> dict:
    name, size = QUANT_FILES.get(quant, QUANT_FILES["standard"])
    target = model_dir() / name
    have = target.stat().st_size if target.is_file() else 0
    return {"quant": quant, "file": name, "bytes": size, "present": have,
            "installed": have == size, "path": str(target)}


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


def _download(url: str, target: Path, size: int, sha256: str,
              progress: Callable[[int, int], None] | None = None,
              timeout: float = 60.0, headers: dict | None = None,
              cancel: threading.Event | None = None) -> Path:
    """按线路表下载（镜像优先、直连垫底），大小与 sha256 对不上就不落盘。"""
    return download_file(github_routes(url), target, size=size, sha256=sha256,
                         progress=progress, cancel=cancel, timeout=timeout, headers=headers)


def download_model(quant: str = "standard",
                   progress: Callable[[int, int], None] | None = None,
                   cancel: threading.Event | None = None) -> dict:
    info = model_status(quant)
    if info["installed"]:
        return {"ok": True, "cached": True, **info}
    require_model_home("local")
    name, size = QUANT_FILES.get(quant, QUANT_FILES["standard"])
    sha256 = QUANT_SHA256.get(quant, QUANT_SHA256["standard"])
    url = MODELSCOPE_API.format(repo=urllib.parse.quote(MODEL_REPO),
                                path=urllib.parse.quote(name))
    log.info("下载本地翻译模型 %s（%d 字节）", name, size)
    _download(url, model_path(quant), size, sha256, progress=progress, timeout=180.0,
              cancel=cancel)
    return {"ok": True, "cached": False, **model_status(quant)}


# ---------- 推理运行时 ----------
def runtime_root() -> Path:
    path = Path(models_dir()) / "runtime"
    path.mkdir(parents=True, exist_ok=True)
    return path


def runtime_exe() -> Path | None:
    """已安装的 llama-server；没有就返回 None。"""
    for candidate in sorted(runtime_root().glob(RUNTIME_EXE_GLOB)):
        if candidate.is_file():
            return candidate
    return None


def runtime_status() -> dict:
    exe = runtime_exe()
    return {"installed": exe is not None, "exe": str(exe) if exe else "",
            "root": str(runtime_root())}


def _pick_asset() -> dict:
    """选这个系统的那个钉死的发布包。返回 {tag, name, url, size, sha256}。"""
    name, size, sha256 = RUNTIME_ASSETS[RUNTIME_ASSET_KEY]
    url = f"https://github.com/{RUNTIME_REPO}/releases/download/{RUNTIME_TAG}/{name}"
    return {"tag": RUNTIME_TAG, "name": name, "url": url, "size": size, "sha256": sha256}


def ensure_runtime(progress: Callable[[int, int], None] | None = None,
                   cancel: threading.Event | None = None) -> dict:
    """下载并解压运行时。已装过就直接返回。"""
    existing = runtime_exe()
    if existing is not None:
        return {"ok": True, "cached": True, "exe": str(existing)}
    asset = _pick_asset()
    tag = asset["tag"]
    target_dir = runtime_root() / f"llama-{tag}"
    target_dir.mkdir(parents=True, exist_ok=True)
    archive = target_dir / asset["name"]
    log.info("下载推理运行时 %s（%d 字节）", asset["name"], asset["size"])
    _download(asset["url"], archive, asset["size"], asset["sha256"], progress=progress,
              timeout=180.0, cancel=cancel)
    safe_extract(archive, target_dir, max_total_bytes=RUNTIME_MAX_UNPACKED,
                 max_entries=RUNTIME_MAX_ENTRIES)
    try:
        archive.unlink()
    except OSError:
        pass
    exe = runtime_exe()
    if exe is None:
        raise RuntimeError("运行时解压后没找到 llama-server")
    return {"ok": True, "cached": False, "tag": tag, "exe": str(exe)}
