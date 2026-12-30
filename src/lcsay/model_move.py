"""把某一个模型搬到用户指定的文件夹。

用户选的是上级文件夹，文件放进它下面对应的子文件夹。只认本软件自己下载的那几个
文件名（指定的位置里可能还有别人的东西）。顺序是：复制 → 核对 → 记下新位置 →
删原件；中途失败或取消，原件和原来的设置都不动。
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import local_models, models, sensevoice_models, speaker_models, tts_local, turn_end
from .i18n import tr
from .paths import custom_model_dirs, models_dir, set_model_home

log = logging.getLogger("model_move")

_CHUNK = 4 * 1024 * 1024


class MoveCanceled(RuntimeError):
    pass


@dataclass
class Result:
    folder: Path                                   # 现在的位置
    moved: int = 0                                 # 搬过去几个文件
    leftover: list[Path] = field(default_factory=list)   # 删不掉、留在原处的
    copied: bool = False                           # 原件在别处，只复制没删


def _names(key: str) -> list[str]:
    if key == "asr":
        return [models.qwen3_model(size).file for size in models.QWEN3_KEYS]
    if key == "sensevoice":
        return [item[0] for item in sensevoice_models.FILES]
    if key == "speaker":
        return [*(m.file for m in speaker_models.EMBED_MODELS.values()),
                "segmentation.onnx", "segmentation.tar.bz2"]
    if key == "turn":
        return [turn_end.FILE]
    if key == "tts":
        return [file.name for files in tts_local.FILES.values() for file in files]
    if key == "ocr":
        from .ocr_models import PACKS, pack_files

        return ["det.onnx", "rec.onnx", "det.yml", "rec.yml", "charset.txt",
                *(name for key in PACKS for name in pack_files(key))]
    if key == "local":
        return [name for name, _size in local_models.QUANT_FILES.values()]
    raise KeyError(key)


def default_folder(key: str) -> Path:
    return models_dir() if key == "asr" else models_dir() / key


def folder(key: str) -> Path:
    custom = custom_model_dirs().get(key)
    return Path(custom) if custom else default_folder(key)


def subfolder(key: str, chosen: Path) -> Path:
    """用户选了 `chosen` 之后实际放哪。选的就是上次那个子文件夹时不再套一层。"""
    name = {"asr": "qwen3-asr", "local": "translate"}.get(key, key)
    return chosen if chosen.name == name else chosen / name


def is_custom(key: str) -> bool:
    return key in custom_model_dirs()


def outside(key: str, model: str = "0.6b") -> Path | None:
    """正在用的模型文件不在 `folder(key)` 里时返回它（HuggingFace 缓存、项目 models/）。
    只有 Qwen3-ASR 会去别处找；`model`：在用的是哪个大小。"""
    if key != "asr":
        return None
    found = models.qwen3_path(model)
    if found is None or found.parent.resolve() == folder(key).resolve():
        return None
    return found


def files(key: str, where: Path | None = None) -> list[Path]:
    """这个模型现有的文件，连同半截下载（.part 及其进度记录）。"""
    where = where or folder(key)
    found: dict[str, Path] = {}
    for name in _names(key):
        for path in where.glob(name + "*"):
            if path.is_file() and not path.name.endswith(".moving"):
                found[path.name] = path
    return list(found.values())


def delete(key: str) -> None:
    """删模型：只删自己的文件；默认位置的空文件夹顺手去掉，用户选的文件夹留着。"""
    for path in files(key):
        path.unlink(missing_ok=True)
    where = folder(key)
    if key != "asr" and not is_custom(key):
        try:
            where.rmdir()
        except OSError:
            pass


def _digest(path: Path, cancel: threading.Event | None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK):
            if cancel is not None and cancel.is_set():
                raise MoveCanceled()
            digest.update(chunk)
    return digest.hexdigest()


def move(key: str, chosen: Path | None,
         progress: Callable[[int, int], None] | None = None,
         cancel: threading.Event | None = None, model: str = "0.6b") -> Result:
    """`chosen=None` 搬回默认位置。失败抛 OSError，取消抛 MoveCanceled。

    在用的文件在别处时（见 `outside`）只复制它，原件不删：别的程序可能也在用。
    自己下载的（两个大小的 Qwen3-ASR 都算）一起搬走。
    """
    source = folder(key)
    target = default_folder(key) if chosen is None else subfolder(key, Path(chosen))
    external = outside(key, model)
    same = target.resolve() == source.resolve()
    own = [] if same else files(key, source)
    stray = external if external is not None and (
        external.parent.resolve() != target.resolve()) else None
    if not own and stray is None and (same or external is not None):
        if external is not None:
            set_model_home(key, None if chosen is None else target)     # 选的就是它所在处
        return Result(target)
    todo = own if stray is None else [*own, stray]
    total = sum(p.stat().st_size for p in todo)
    target.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(target).free
    if free < total:
        raise OSError(tr("那个盘空间不够：需要 {need} MB，只剩 {free} MB",
                         need=total // 1048576 + 1, free=free // 1048576))
    done = 0
    written: list[Path] = []
    try:
        for path in todo:
            final = target / path.name
            temp = target / (path.name + ".moving")
            written.append(temp)
            source_hash = hashlib.sha256()
            with path.open("rb") as reader, temp.open("wb") as writer:
                while chunk := reader.read(_CHUNK):
                    if cancel is not None and cancel.is_set():
                        raise MoveCanceled()
                    writer.write(chunk)
                    source_hash.update(chunk)
                    done += len(chunk)
                    if progress is not None:
                        progress(done, total)
                writer.flush()
                os.fsync(writer.fileno())
            if _digest(temp, cancel) != source_hash.hexdigest():
                raise OSError(tr("复制过去的文件和原件对不上：{name}", name=path.name))
            existed = final.exists()
            os.replace(temp, final)
            if not existed:
                written.append(final)
        set_model_home(key, None if chosen is None else target)
    except BaseException:
        for path in written:
            path.unlink(missing_ok=True)
        raise
    result = Result(target, len(todo), copied=stray is not None)
    for path in own:
        try:
            path.unlink()
        except OSError as exc:
            log.warning("原文件删不掉（可能还被占用）：%s", exc)
            result.leftover.append(path)
    return result
