"""删除下载过的模型文件（之后可以重新下载）。只删数据目录里本软件自己下的东西。"""

from __future__ import annotations

from pathlib import Path

from . import local_models, model_move, models, sensevoice_models
from .settings import ONLINE_ASR


def _drop_file(target: Path) -> None:
    """连同半截下载（.part 及其进度记录）一起删。"""
    for path in target.parent.glob(target.name + "*"):
        path.unlink(missing_ok=True)


def asr_location(backend: str, model: str = "0.6b") -> Path:
    if backend == "sensevoice":
        return sensevoice_models.model_dir()
    return models.qwen3_path(model) or models.qwen3_target(model)


def asr_deletable(backend: str, model: str = "0.6b") -> bool:
    """别处找到的模型（HuggingFace 缓存、项目 models/）不归本软件管，不删。"""
    if backend == "sensevoice":
        return bool(model_move.files("sensevoice"))
    if backend in ONLINE_ASR:
        return False
    target = models.qwen3_target(model)
    return any(target.parent.glob(target.name + "*"))


def delete_asr(backend: str, model: str = "0.6b") -> None:
    """Qwen3-ASR 只删选中的那个大小，另一个留着。"""
    if backend == "sensevoice":
        model_move.delete("sensevoice")
    elif backend not in ONLINE_ASR:
        _drop_file(models.qwen3_target(model))


def speaker_deletable() -> bool:
    return bool(model_move.files("speaker"))


def delete_speaker() -> None:
    model_move.delete("speaker")


def ocr_deletable() -> bool:
    return bool(model_move.files("ocr"))


def delete_ocr() -> None:
    model_move.delete("ocr")


def local_mt_deletable(quant: str) -> bool:
    target = local_models.model_path(quant)
    return any(target.parent.glob(target.name + "*"))


def delete_local_mt(quant: str) -> None:
    _drop_file(local_models.model_path(quant))
