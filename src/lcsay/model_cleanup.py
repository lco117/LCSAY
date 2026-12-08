"""删除下载过的模型文件（之后可以重新下载）。只删数据目录里本软件自己下的东西。"""

from __future__ import annotations

import shutil
from pathlib import Path

from . import local_models, models, ocr_models, sensevoice_models, speaker_models


def _drop_file(target: Path) -> None:
    """连同半截下载（.part 及其进度记录）一起删。"""
    for path in target.parent.glob(target.name + "*"):
        path.unlink(missing_ok=True)


def _drop_folder(folder: Path) -> None:
    if folder.exists():
        shutil.rmtree(folder)


def _has_files(folder: Path) -> bool:
    return folder.is_dir() and any(p.is_file() for p in folder.rglob("*"))


def asr_location(backend: str) -> Path:
    if backend == "sensevoice":
        return sensevoice_models.model_dir()
    return models.qwen3_path() or models.qwen3_target()


def asr_deletable(backend: str) -> bool:
    """别处找到的模型（HuggingFace 缓存、项目 models/）不归本软件管，不删。"""
    if backend == "sensevoice":
        return _has_files(sensevoice_models.model_dir())
    if backend == "edge":
        return False
    target = models.qwen3_target()
    return any(target.parent.glob(target.name + "*"))


def delete_asr(backend: str) -> None:
    if backend == "sensevoice":
        _drop_folder(sensevoice_models.model_dir())
    elif backend != "edge":
        _drop_file(models.qwen3_target())


def speaker_deletable() -> bool:
    return _has_files(speaker_models.speaker_dir())


def delete_speaker() -> None:
    _drop_folder(speaker_models.speaker_dir())


def ocr_deletable() -> bool:
    return _has_files(ocr_models.ocr_dir())


def delete_ocr() -> None:
    _drop_folder(ocr_models.ocr_dir())


def local_mt_deletable(quant: str) -> bool:
    target = local_models.model_path(quant)
    return any(target.parent.glob(target.name + "*"))


def delete_local_mt(quant: str) -> None:
    _drop_file(local_models.model_path(quant))
