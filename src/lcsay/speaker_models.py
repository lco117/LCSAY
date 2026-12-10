"""说话人识别用的两个小模型：定位与下载。

- CAM++ 声纹（3D-Speaker，Apache-2.0）：单个 onnx，约 27 MB。
- pyannote segmentation-3.0（MIT）：判断一段里是不是有多个人，约 6 MB，
  发布物是 tar.bz2，这里只取出里面的 `model.onnx`。

两个都从 sherpa-onnx 的 GitHub 发布页取，大小与 sha256 钉死。
"""

from __future__ import annotations

import hashlib
import logging
import os
import tarfile
import threading
from collections.abc import Callable
from pathlib import Path

from .downloader import download_file
from .local_models import github_routes
from .paths import model_home, models_dir, require_model_home

log = logging.getLogger("speaker_models")

_BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download"

EMBED_URL = (f"{_BASE}/speaker-recongition-models/"
             "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx")
EMBED_SIZE = 28_281_139
EMBED_SHA256 = "e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25"

SEG_URL = (f"{_BASE}/speaker-segmentation-models/"
           "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2")
SEG_ARCHIVE_SIZE = 6_958_444
SEG_ARCHIVE_SHA256 = "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488"
SEG_MEMBER = "sherpa-onnx-pyannote-segmentation-3-0/model.onnx"
SEG_SIZE = 5_992_913
SEG_SHA256 = "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079"

TOTAL_BYTES = EMBED_SIZE + SEG_ARCHIVE_SIZE


def speaker_dir() -> Path:
    return model_home("speaker", Path(models_dir()) / "speaker")


def embed_path() -> Path:
    return speaker_dir() / "campplus.onnx"


def segmentation_path() -> Path:
    return speaker_dir() / "segmentation.onnx"


def _present(path: Path, size: int) -> bool:
    return path.is_file() and path.stat().st_size == size


def status() -> dict:
    embed = _present(embed_path(), EMBED_SIZE)
    seg = _present(segmentation_path(), SEG_SIZE)
    return {
        "dir": str(speaker_dir()),
        "installed": embed and seg,
        "total_bytes": TOTAL_BYTES,
        "present_bytes": (EMBED_SIZE if embed else 0) + (SEG_ARCHIVE_SIZE if seg else 0),
    }


def extract_member(archive: Path, member: str, target: Path, size: int, sha256: str) -> Path:
    """从压缩包里只读出一个文件：按名字取、大小与哈希都对上才落盘，不解压到任何别的路径。"""
    with tarfile.open(archive, "r:bz2") as tar:
        info = tar.getmember(member)
        if not info.isfile() or info.size != size:
            raise OSError(f"压缩包里的 {member} 不是预期的文件")
        handle = tar.extractfile(info)
        if handle is None:
            raise OSError(f"读不出压缩包里的 {member}")
        data = handle.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
        raise OSError(f"压缩包里的 {member} 校验不符")
    part = target.with_suffix(target.suffix + ".part")
    part.write_bytes(data)
    os.replace(part, target)
    return target


def download(progress: Callable[[int, int], None] | None = None,
             cancel: threading.Event | None = None) -> dict:
    """下齐两个模型。中断抛 `DownloadCanceled`，半截 `.part` 留着续传。"""
    def report(base: int):
        if progress is None:
            return None
        return lambda have, _total: progress(base + have, TOTAL_BYTES)

    require_model_home("speaker")
    if not _present(embed_path(), EMBED_SIZE):
        download_file(github_routes(EMBED_URL), embed_path(), size=EMBED_SIZE,
                      sha256=EMBED_SHA256, progress=report(0), cancel=cancel)
    if not _present(segmentation_path(), SEG_SIZE):
        archive = speaker_dir() / "segmentation.tar.bz2"
        download_file(github_routes(SEG_URL), archive, size=SEG_ARCHIVE_SIZE,
                      sha256=SEG_ARCHIVE_SHA256, progress=report(EMBED_SIZE), cancel=cancel)
        try:
            extract_member(archive, SEG_MEMBER, segmentation_path(), SEG_SIZE, SEG_SHA256)
        finally:
            try:
                archive.unlink()
            except OSError:
                pass
    if progress is not None:
        progress(TOTAL_BYTES, TOTAL_BYTES)
    return {"ok": True}
