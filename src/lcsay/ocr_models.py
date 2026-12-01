"""图像识别模型的定位、下载与字符表提取。

模型来自魔搭社区的官方仓库（Apache-2.0，已核实）：

- 检测 `PaddlePaddle/PP-OCRv6_small_det_onnx`：`inference.onnx` 9,880,512 字节
  + `inference.yml` 885 字节（只有后处理参数：阈值、unclip 比例）。
- 识别 `PaddlePaddle/PP-OCRv6_small_rec_onnx`：`inference.onnx` 21,159,378 字节
  + `inference.yml` 150,579 字节（**字符表就藏在这份 yml 里**，18708 个字符）。

合计约 29.6 MB，所以不内置进安装包，首次使用时下载。

两个文件都从同一个 `inference.yml` 里读，所以这里的下载是"两个仓库各两个文件"，
一共四次请求。字符表解析出来之后缓存成 `charset.txt`，避免每次启动都扫 15 万字节
的 YAML（解析本身不到 50 毫秒，但缓存还能让用户直接打开看一眼字符集）。
"""

from __future__ import annotations

import logging
import os
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from . import __version__
from .models import DownloadCanceled
from .paths import models_dir

log = logging.getLogger("ocr_models")

REPO_DET = "PaddlePaddle/PP-OCRv6_small_det_onnx"
REPO_REC = "PaddlePaddle/PP-OCRv6_small_rec_onnx"

#: 需要下载的文件（仓库名, 文件名, 字节数）。字节数用来判断"下完了没有"。
FILES: tuple[tuple[str, str, str, int], ...] = (
    ("det", REPO_DET, "inference.onnx", 9_880_512),
    ("det", REPO_DET, "inference.yml", 885),
    ("rec", REPO_REC, "inference.onnx", 21_159_378),
    ("rec", REPO_REC, "inference.yml", 150_579),
)

MODELSCOPE_API = "https://modelscope.cn/api/v1/models/{repo}/repo?Revision=master&FilePath={path}"
TOTAL_BYTES = sum(item[3] for item in FILES)


def ocr_dir() -> Path:
    path = Path(models_dir()) / "ocr"
    path.mkdir(parents=True, exist_ok=True)
    return path


def det_path() -> Path:
    return ocr_dir() / "det.onnx"


def rec_path() -> Path:
    return ocr_dir() / "rec.onnx"


def charset_path() -> Path:
    return ocr_dir() / "charset.txt"


def _yml_path(kind: str) -> Path:
    return ocr_dir() / f"{kind}.yml"


def status() -> dict:
    """当前安装状态：缺哪些文件、总字节、是否可用。"""
    missing = []
    present = 0
    for kind, _repo, name, size in FILES:
        target = det_path() if (kind == "det" and name.endswith(".onnx")) else \
            rec_path() if name.endswith(".onnx") else _yml_path(kind)
        if target.is_file() and target.stat().st_size >= size * 0.995:
            present += target.stat().st_size
        else:
            missing.append(f"{kind}/{name}")
    return {
        "dir": str(ocr_dir()),
        "total_bytes": TOTAL_BYTES,
        "present_bytes": present,
        "missing": missing,
        "installed": not missing,
    }


def _download(repo: str, name: str, target: Path, size: int,
              progress: Callable[[int, int], None] | None = None,
              timeout: float = 60.0,
              cancel: threading.Event | None = None) -> Path:
    """单文件下载（带断点续传的简化版：先落 .part，下完再改名）。"""
    url = MODELSCOPE_API.format(repo=urllib.parse.quote(repo), path=urllib.parse.quote(name))
    part = target.with_suffix(target.suffix + ".part")
    offset = part.stat().st_size if part.is_file() else 0
    headers = {"User-Agent": f"LCSAY/{__version__} (+https://github.com/lco117/LCSAY)"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response, \
            open(part, "ab" if offset else "wb") as handle:
        while True:
            if cancel is not None and cancel.is_set():
                # 半截文件留在盘上：下次续传接着下，不用从零开始
                raise DownloadCanceled(f"{name} 已中断")
            chunk = response.read(256 * 1024)
            if not chunk:
                break
            handle.write(chunk)
            offset += len(chunk)
            if progress is not None:
                progress(offset, size)
    if part.stat().st_size < size * 0.995:
        raise OSError(f"{name} 下载不完整（{part.stat().st_size}/{size} 字节）")
    os.replace(part, target)
    return target


def download(progress: Callable[[int, int], None] | None = None,
             cancel: threading.Event | None = None) -> dict:
    """下载全部四个文件。`progress(已下载, 总量)` 用于界面进度。

    `cancel` 一旦被 set，当前文件立刻收手并抛 `DownloadCanceled`：已下好的
    文件留着，正在下的 `.part` 也留着（下次续传）。
    """
    done = 0
    began = time.time()
    for kind, repo, name, size in FILES:
        target = det_path() if (kind == "det" and name.endswith(".onnx")) else \
            rec_path() if name.endswith(".onnx") else _yml_path(kind)
        if target.is_file() and target.stat().st_size >= size * 0.995:
            done += size
            if progress is not None:
                progress(done, TOTAL_BYTES)
            continue
        log.info("下载 %s/%s（%d 字节）", kind, name, size)
        _download(repo, name, target, size,
                  progress=(lambda have, total, base=done: progress(base + have, TOTAL_BYTES))
                  if progress is not None else None,
                  cancel=cancel)
        done += size
    charset = extract_charset()
    return {"ok": bool(charset), "charset": len(charset), "bytes": done,
            "seconds": round(time.time() - began, 1)}


def extract_charset(force: bool = False) -> list[str]:
    """从识别的 `inference.yml` 里取出字符表，并缓存成 charset.txt。

    解析细节：YAML 列表项的缩进是固定的 `  - `，**不能先 strip 再判断** ——
    字符表里有一个全角空格（U+3000），strip 会把它当空白吃掉，那一行就只剩 `-`，
    解析会在第 1789 项左右提前结束（字典从 18708 项变成 1748 项，识别结果全是乱码）。
    """
    cache = charset_path()
    if cache.is_file() and not force:
        text = cache.read_text(encoding="utf-8")
        if text:
            return text.split("\n")[:-1] if text.endswith("\n") else text.split("\n")
    yml = _yml_path("rec")
    if not yml.is_file():
        return []
    lines = yml.read_text(encoding="utf-8", errors="replace").splitlines()
    start = None
    for index, line in enumerate(lines):
        if line.strip().startswith("character_dict:"):
            start = index + 1
            break
    if start is None:
        log.info("识别模型的 yml 里没有 character_dict")
        return []
    chars: list[str] = []
    for line in lines[start:]:
        if not line.startswith("  - "):
            break
        value = line[4:]
        if len(value) >= 2 and value[0] == value[-1] == "'":
            value = value[1:-1].replace("''", "'")
        elif len(value) >= 2 and value[0] == value[-1] == '"':
            value = value[1:-1].replace('""', '"')
        chars.append(value)
    if chars:
        cache.write_text("\n".join(chars) + "\n", encoding="utf-8")
        log.info("字符表已提取：%d 个字符", len(chars))
    return chars
