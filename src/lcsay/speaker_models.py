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
from dataclasses import dataclass
from pathlib import Path

from .downloader import download_file
from .local_models import github_routes
from .paths import model_home, models_dir, require_model_home

log = logging.getLogger("speaker_models")

#: 我们自己的魔搭镜像，文件名和 GitHub 上的一样；下不动再走 GitHub
MODELSCOPE_API = ("https://modelscope.cn/api/v1/models/aawdawd/lcsay-speaker-models/repo"
                  "?Revision=master&FilePath={name}")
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


def routes(url: str) -> list[str]:
    return [MODELSCOPE_API.format(name=url.rsplit("/", 1)[1]), *github_routes(url)]


def speaker_dir() -> Path:
    return model_home("speaker", Path(models_dir()) / "speaker")


@dataclass(frozen=True)
class EmbedModel:
    """一个可选的声纹模型。三个都是 3D-Speaker 的 CAM++，只是训练语料不同。

    `scale`：整句声纹相似度的整体偏移（同一个人说的整句，英文版得分偏低），
    认人线、新建人线乘它；`turn_sim`、`verify_sim`：句内换人检测用的两条线。
    数字是在 sherpa-onnx 自带的三人录音和一段英文对谈上量的。
    """

    id: str
    label: str
    hint: str
    file: str
    url: str
    size: int
    sha256: str
    scale: float = 1.0
    turn_sim: float = 0.38
    verify_sim: float = 0.62
    window_scale: float = 1.0     # 句内 1.5 秒窗口的相似度整体偏低多少（同一人，英文版约七成）


_REC = f"{_BASE}/speaker-recongition-models"
EMBED_MODELS: dict[str, EmbedModel] = {
    "zh": EmbedModel(
        "zh", "中文（原有）", "只用中文时可以保持这个；听英文对谈会经常分不开",
        "campplus.onnx", EMBED_URL, EMBED_SIZE, EMBED_SHA256),
    "zhen": EmbedModel(
        "zhen", "中英通用（推荐）", "中文不掉，英文准很多，大小和速度和原来一样",
        "campplus-zhen.onnx",
        f"{_REC}/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
        28_281_165,
        "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b",
        scale=0.85, turn_sim=0.30, verify_sim=0.55, window_scale=0.75),
    "en": EmbedModel(
        "en", "英文专用", "英文最准，中文略差一点；只看英文内容时选它",
        "campplus-en.onnx",
        f"{_REC}/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
        29_596_979,
        "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5",
        scale=0.85, turn_sim=0.25, verify_sim=0.50, window_scale=0.7),
}
DEFAULT_EMBED = "zhen"


def embed_model(key: object = None) -> EmbedModel:
    return EMBED_MODELS.get(str(key), EMBED_MODELS[DEFAULT_EMBED])


def embed_path(key: object = "zh") -> Path:
    return speaker_dir() / embed_model(key).file


def segmentation_path() -> Path:
    return speaker_dir() / "segmentation.onnx"


def _present(path: Path, size: int) -> bool:
    return path.is_file() and path.stat().st_size == size


def segmentation_installed() -> bool:
    return _present(segmentation_path(), SEG_SIZE)


#: 说话人识别和「多人」标记都会来下分段模型：同一时间只下一份
_seg_lock = threading.Lock()


def download_segmentation(progress: Callable[[int, int], None] | None = None,
                          cancel: threading.Event | None = None) -> None:
    """只下分段模型。中断抛 `DownloadCanceled`。"""
    require_model_home("speaker")
    with _seg_lock:
        if segmentation_installed():
            return
        archive = speaker_dir() / "segmentation.tar.bz2"
        download_file(routes(SEG_URL), archive, size=SEG_ARCHIVE_SIZE,
                      sha256=SEG_ARCHIVE_SHA256, progress=progress, cancel=cancel)
        try:
            extract_member(archive, SEG_MEMBER, segmentation_path(), SEG_SIZE, SEG_SHA256)
        finally:
            try:
                archive.unlink()
            except OSError:
                pass


def status(key: object = "zh") -> dict:
    """`key`：要看的声纹模型。默认 "zh" 是为了老调用方（只关心是不是装过）。"""
    model = embed_model(key)
    embed = _present(embed_path(model.id), model.size)
    seg = _present(segmentation_path(), SEG_SIZE)
    return {
        "dir": str(speaker_dir()),
        "installed": embed and seg,
        "embed_installed": embed,
        "total_bytes": model.size + SEG_ARCHIVE_SIZE,
        "present_bytes": (model.size if embed else 0) + (SEG_ARCHIVE_SIZE if seg else 0),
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
             cancel: threading.Event | None = None, key: object = "zh") -> dict:
    """下齐分段模型和 `key` 这个声纹模型。中断抛 `DownloadCanceled`，半截 `.part` 留着续传。"""
    model = embed_model(key)
    total = model.size + SEG_ARCHIVE_SIZE

    def report(base: int):
        if progress is None:
            return None
        return lambda have, _total: progress(base + have, total)

    require_model_home("speaker")
    if not _present(embed_path(model.id), model.size):
        download_file(routes(model.url), embed_path(model.id), size=model.size,
                      sha256=model.sha256, progress=report(0), cancel=cancel)
    download_segmentation(report(model.size), cancel)
    if progress is not None:
        progress(total, total)
    return {"ok": True}
