"""SenseVoice Small 模型的定位与下载。

来源：魔搭官方仓 `iic/SenseVoiceSmall-onnx`（Apache-2.0，模型卡写明），三个文件合计约 231 MiB：

| 文件 | 字节 | 用途 |
|---|---|---|
| model_quant.onnx | 241,216,270 | int8 量化模型 |
| am.mvn | 11,203 | 特征归一化（均值 / 标准差） |
| tokens.json | 352,064 | 词表 |

大小与 sha256 钉死（魔搭文件清单给出，且与本机实际下载逐字节核对过）：模型文件会被
onnxruntime 直接加载，被换掉内容就等于跑任意模型，所以这层必须有。

线路：官方仓优先；`MIRROR_REPO` 是自建的魔搭镜像仓（字节一致，sha256 不变），
官方仓下架或改名时兜底。环境变量 `LCSAY_SENSEVOICE_REPO` 可临时加一个仓库排在最前。
"""

from __future__ import annotations

import logging
import os
import threading
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path

from .downloader import download_file
from .models import DownloadCanceled  # noqa: F401  (界面层从这里取中断异常)
from .paths import model_home, models_dir, require_model_home

log = logging.getLogger("sensevoice_models")

OFFICIAL_REPO = "iic/SenseVoiceSmall-onnx"
#: 自建镜像仓（上传流程同 Qwen3-ASR，见 docs/RELEASE.md「模型分发」）。空 = 没有镜像。
MIRROR_REPO = ""
REPO_ENV = "LCSAY_SENSEVOICE_REPO"

#: (文件名, 字节数, sha256)
FILES: tuple[tuple[str, int, str], ...] = (
    ("model_quant.onnx", 241_216_270,
     "21dc965f689a78d1604717bf561e40d5a236087c85a95584567835750549e822"),
    ("am.mvn", 11_203,
     "29b3c740a2c0cfc6b308126d31d7f265fa2be74f3bb095cd2f143ea970896ae5"),
    ("tokens.json", 352_064,
     "a2594fc1474e78973149cba8cd1f603ebed8c39c7decb470631f66e70ce58e97"),
)
TOTAL_BYTES = sum(item[1] for item in FILES)

MODELSCOPE_API = "https://modelscope.cn/api/v1/models/{repo}/repo?Revision=master&FilePath={path}"


def model_dir() -> Path:
    return model_home("sensevoice", Path(models_dir()) / "sensevoice", create=False)


def _present(name: str, size: int) -> bool:
    target = model_dir() / name
    return target.is_file() and target.stat().st_size == size


def installed() -> bool:
    return all(_present(name, size) for name, size, _sha in FILES)


def model_path() -> Path | None:
    """三个文件都在就返回目录，否则 None（和 `models.qwen3_path` 同一个用法）。"""
    return model_dir() if installed() else None


def repos() -> list[str]:
    """按顺序试的魔搭仓库：环境变量 → 官方 → 自建镜像，去重。"""
    out: list[str] = []
    for repo in ((os.environ.get(REPO_ENV) or "").strip().strip("/"), OFFICIAL_REPO, MIRROR_REPO):
        if repo and "/" in repo and repo not in out:
            out.append(repo)
    return out


def urls_for(name: str) -> list[str]:
    return [MODELSCOPE_API.format(repo=urllib.parse.quote(repo), path=urllib.parse.quote(name))
            for repo in repos()]


def status() -> dict:
    present = sum(size for name, size, _sha in FILES if _present(name, size))
    return {
        "dir": str(model_dir()),
        "total_bytes": TOTAL_BYTES,
        "present_bytes": present,
        "installed": present == TOTAL_BYTES,
    }


def download(progress: Callable[[int, int], None] | None = None,
             cancel: threading.Event | None = None) -> dict:
    """下载缺的文件。`progress(已下载, 总量)` 给界面进度条。

    `cancel` 被 set 时当前文件立刻收手并抛 `DownloadCanceled`：已下好的文件留着，
    正在下的 `.part` 也留着供下次续传。
    """
    require_model_home("sensevoice")
    model_dir().mkdir(parents=True, exist_ok=True)
    done = 0
    began = time.time()
    for name, size, sha256 in FILES:
        if _present(name, size):
            done += size
            if progress is not None:
                progress(done, TOTAL_BYTES)
            continue
        log.info("下载 SenseVoice %s（%d 字节）", name, size)
        download_file(
            urls_for(name), model_dir() / name, size=size, sha256=sha256,
            progress=(lambda have, _total, base=done: progress(base + have, TOTAL_BYTES))
            if progress is not None else None,
            cancel=cancel, timeout=120.0)
        done += size
    return {"ok": installed(), "bytes": done, "seconds": round(time.time() - began, 1)}
