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
import threading
import time
import urllib.parse
from collections.abc import Callable
from functools import partial
from pathlib import Path

from .downloader import download_file
from .models import DownloadCanceled  # noqa: F401  (界面层从这里取中断异常)
from .paths import model_home, models_dir, require_model_home

log = logging.getLogger("ocr_models")

REPO_DET = "PaddlePaddle/PP-OCRv6_small_det_onnx"
REPO_REC = "PaddlePaddle/PP-OCRv6_small_rec_onnx"

#: 需要下载的文件（类别, 仓库名, 文件名, 字节数, sha256）。大小与 sha256 都对上才算下完
#: （魔搭文件清单给出，且与本机实际文件逐字节核对过）。
FILES: tuple[tuple[str, str, str, int, str], ...] = (
    ("det", REPO_DET, "inference.onnx", 9_880_512,
     "d73e0058b7a8086bbd57f3d10b8bcd4ff95363f67e06e2762b5e814fe9c9410e"),
    ("det", REPO_DET, "inference.yml", 885,
     "193f435274bf9f0b5f71a929bbfbcf148282df7e633b34e7c373e8f44741b516"),
    ("rec", REPO_REC, "inference.onnx", 21_159_378,
     "5435fd747c9e0efe15a96d0b378d5bd157e9492ed8fd80edf08f30d02fa24634"),
    ("rec", REPO_REC, "inference.yml", 150_579,
     "ab078671bb49f06228eadccd34f1bb501e157f7a047095ffb943ba81512c77d1"),
)

MODELSCOPE_API = "https://modelscope.cn/api/v1/models/{repo}/repo?Revision=master&FilePath={path}"
TOTAL_BYTES = sum(item[3] for item in FILES)

#: 语言包：官方 PP-OCRv5 各文字体系的识别模型（Apache-2.0）。检测模型和语言无关，继续用上面那个。
#: 目前只放韩文；拉丁、西里尔、泰、阿拉伯等官方也有同格式的包，要加时补一条并更新 PACK_ORDER。
#: 魔搭与 Hugging Face 上同一文件的 sha256 逐个核对过，完全一致。
#: 键 -> (仓库, onnx 字节数, onnx sha256, yml 字节数, yml sha256)
PACKS: dict[str, tuple[str, int, str, int, str]] = {
    "korean": ("PaddlePaddle/korean_PP-OCRv5_mobile_rec_onnx", 13_418_787,
               "92f0b7785e64fc9090106a241cf4c1eb97472824558272751b88a2a4476d3a08", 96_039,
               "f757fa1c40e99edcf27e9cce879b93eb2a51fa46f5ef39095689b8c37dd75998"),
}
PACKS_BYTES = sum(item[1] + item[3] for item in PACKS.values())
#: 试读的先后：字形和主模型差得越远越靠前
PACK_ORDER = ("korean",)


def ocr_dir() -> Path:
    return model_home("ocr", Path(models_dir()) / "ocr")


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
    for kind, _repo, name, size, _sha in FILES:
        target = _target_for(kind, name)
        if target.is_file() and target.stat().st_size == size:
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


def _target_for(kind: str, name: str) -> Path:
    if name.endswith(".onnx"):
        return det_path() if kind == "det" else rec_path()
    return _yml_path(kind)


def _download(repo: str, name: str, target: Path, size: int, sha256: str,
              progress: Callable[[int, int], None] | None = None,
              timeout: float = 60.0,
              cancel: threading.Event | None = None) -> Path:
    """单文件下载：大小与 sha256 都对上才落盘；半截 `.part` 留着供续传。"""
    url = MODELSCOPE_API.format(repo=urllib.parse.quote(repo), path=urllib.parse.quote(name))
    return download_file([url], target, size=size, sha256=sha256, progress=progress,
                         cancel=cancel, timeout=timeout)


#: 「屏幕翻译」页和看名牌都会来下：同一时间只下一份，后来的等前一个下完、只补缺的
_download_lock = threading.Lock()


def download(progress: Callable[[int, int], None] | None = None,
             cancel: threading.Event | None = None) -> dict:
    """下载全部四个文件。`progress(已下载, 总量)` 用于界面进度。

    `cancel` 一旦被 set，当前文件立刻收手并抛 `DownloadCanceled`：已下好的
    文件留着，正在下的 `.part` 也留着（下次续传）。
    """
    require_model_home("ocr")
    with _download_lock:
        return _download_all(progress, cancel)


def _download_all(progress: Callable[[int, int], None] | None,
                  cancel: threading.Event | None) -> dict:
    done = 0
    began = time.time()
    for kind, repo, name, size, sha256 in FILES:
        target = _target_for(kind, name)
        if target.is_file() and target.stat().st_size == size:
            done += size
            if progress is not None:
                progress(done, TOTAL_BYTES)
            continue
        log.info("下载 %s/%s（%d 字节）", kind, name, size)
        _download(repo, name, target, size, sha256,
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
    chars = _parse_charset(yml.read_text(encoding="utf-8", errors="replace").splitlines())
    if not chars:
        log.info("识别模型的 yml 里没有 character_dict")
    if chars:
        cache.write_text("\n".join(chars) + "\n", encoding="utf-8")
        log.info("字符表已提取：%d 个字符", len(chars))
    return chars


def _parse_charset(lines: list[str]) -> list[str]:
    """yml 里 `character_dict:` 下面那串 `  - 字符`。"""
    start = None
    for index, line in enumerate(lines):
        if line.strip().startswith("character_dict:"):
            start = index + 1
            break
    if start is None:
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
    return chars


# ---------- 语言包 ----------

def pack_files(key: str) -> tuple[str, str, str]:
    """这个语言包落在本机的三个文件名：(onnx, yml, 字符表)。平铺在识别模型的文件夹里。"""
    return f"rec_{key}.onnx", f"rec_{key}.yml", f"charset_{key}.txt"


def pack_installed(key: str) -> bool:
    item = PACKS[key]
    onnx, yml, _charset = pack_files(key)
    folder = ocr_dir()
    return ((folder / onnx).is_file() and (folder / onnx).stat().st_size == item[1]
            and (folder / yml).is_file() and (folder / yml).stat().st_size == item[3])


def packs_status() -> dict:
    """语言包的安装情况：装了哪些、缺哪些、已下载字节数。"""
    have = [key for key in PACKS if pack_installed(key)]
    present = 0
    for key in PACKS:
        onnx, yml, _charset = pack_files(key)
        for name, size in ((onnx, PACKS[key][1]), (yml, PACKS[key][3])):
            path = ocr_dir() / name
            if path.is_file() and path.stat().st_size == size:
                present += size
    return {"installed": have, "missing": [key for key in PACKS if key not in have],
            "total": len(PACKS), "total_bytes": PACKS_BYTES, "present_bytes": present,
            "complete": len(have) == len(PACKS)}


def pack_charset(key: str) -> list[str]:
    """语言包的字符表（第一次从 yml 里取出来缓存）。"""
    _onnx, yml, cache = pack_files(key)
    cached = ocr_dir() / cache
    if cached.is_file():
        text = cached.read_text(encoding="utf-8")
        if text:
            return text.split("\n")[:-1] if text.endswith("\n") else text.split("\n")
    path = ocr_dir() / yml
    if not path.is_file():
        return []
    chars = _parse_charset(path.read_text(encoding="utf-8", errors="replace").splitlines())
    if chars:
        cached.write_text("\n".join(chars) + "\n", encoding="utf-8")
    return chars


def installed_packs() -> dict[str, tuple[Path, Callable[[], list[str]]]]:
    """装好的语言包：键 -> (onnx 路径, 取字符表的函数)。按试读顺序。"""
    return {key: (ocr_dir() / pack_files(key)[0], partial(pack_charset, key))
            for key in PACK_ORDER if key in PACKS and pack_installed(key)}


def download_packs(progress: Callable[[int, int], None] | None = None,
                   cancel: threading.Event | None = None, base: int = 0,
                   total: int | None = None) -> dict:
    """下载全部语言包。`base`/`total` 让它能接在识别模型后面共用一条进度。"""
    require_model_home("ocr")
    total = PACKS_BYTES if total is None else total
    done = base
    began = time.time()
    for key in PACK_ORDER:
        repo, onnx_size, onnx_sha, yml_size, yml_sha = PACKS[key]
        onnx, yml, _charset = pack_files(key)
        for name, remote, size, sha in ((onnx, "inference.onnx", onnx_size, onnx_sha),
                                        (yml, "inference.yml", yml_size, yml_sha)):
            target = ocr_dir() / name
            if target.is_file() and target.stat().st_size == size:
                done += size
                if progress is not None:
                    progress(done, total)
                continue
            log.info("下载语言包 %s/%s（%d 字节）", key, remote, size)
            _download(repo, remote, target, size, sha,
                      progress=(lambda have, _t, at=done: progress(at + have, total))
                      if progress is not None else None, cancel=cancel)
            done += size
        pack_charset(key)
    return {"ok": True, "packs": len(PACKS), "bytes": done - base,
            "seconds": round(time.time() - began, 1)}


def download_everything(progress: Callable[[int, int], None] | None = None,
                        cancel: threading.Event | None = None) -> dict:
    """识别模型（没装的话）加全部语言包，一条进度。"""
    total = TOTAL_BYTES + PACKS_BYTES
    base = download(progress=(lambda have, _t: progress(have, total))
                    if progress is not None else None, cancel=cancel)
    packs = download_packs(progress, cancel, base=TOTAL_BYTES, total=total)
    seconds = round(base["seconds"] + packs["seconds"], 1)
    return {**base, "packs": packs["packs"], "seconds": seconds}
