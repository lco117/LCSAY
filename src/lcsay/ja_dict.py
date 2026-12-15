"""日语分词词典（janome）：按需下载，不随发行包带。

janome 是纯 Python 包（Apache-2.0，内含 mecab-ipadic 词典），整个轮子约 19 MiB、
解开约 112 MiB。从 PyPI 镜像取轮子（大小与 sha256 钉死），解到数据目录，用到时把那个
目录挂到 `sys.path` 末尾导入。首次导入要编译词典（约十秒），所以下载完当场做掉。
"""

from __future__ import annotations

import gc
import logging
import shutil
import sys
import threading
from pathlib import Path
from typing import Any

from . import downloader
from .gpulib import MIRRORS
from .paths import data_dir

log = logging.getLogger("ja_dict")

VERSION = "0.5.2"
WHEEL = f"janome-{VERSION}-py3-none-any.whl"
WHEEL_PATH = ("packages/b7/12/0866314fafc3e2a9f24ec2093b7a1524ce5df751f5447c9fd83b6650b900/"
              + WHEEL)
SIZE = 19_650_947
SHA256 = "216c78e3f24ae5f25a20a5e3b4386432f4b85b3a4c367fb485dd849b866ce1eb"
_MAX_EXTRACT = 256 * 1024 * 1024
_DONE = ".complete"

_lock = threading.Lock()
_tokenizer: Any = None
_failed = False


def urls() -> list[str]:
    return [f"{base}/{WHEEL_PATH}" for base in MIRRORS]


def folder() -> Path:
    return data_dir() / "runtime" / f"janome-{VERSION}"


def installed() -> bool:
    return (folder() / _DONE).is_file()


def download(progress: downloader.Progress | None = None,
             cancel: threading.Event | None = None) -> None:
    """下载、解压、预加载一次。失败抛异常。"""
    global _failed
    root = folder()
    root.parent.mkdir(parents=True, exist_ok=True)
    archive = root.parent / WHEEL
    downloader.download_file(urls(), archive, size=SIZE, sha256=SHA256,
                             progress=progress, cancel=cancel)
    shutil.rmtree(root, ignore_errors=True)
    downloader.safe_extract(archive, root, max_total_bytes=_MAX_EXTRACT)
    (root / _DONE).write_text(SHA256, encoding="ascii")
    archive.unlink(missing_ok=True)
    _failed = False
    if tokenizer() is None:
        (root / _DONE).unlink(missing_ok=True)
        raise OSError("日语词典装好了但加载不了")


def _release() -> None:
    """放掉 janome 全局那份词典：它用类属性存着单例、一直开着文件，不放 Windows 删不掉。"""
    module = sys.modules.get("janome.system_dic")
    if module is None:
        return
    for name in ("MMapSystemDictionary", "SystemDictionary"):
        cls = getattr(module, name, None)
        held = getattr(cls, f"_{name}__INSTANCE", None)
        if held is None:
            continue
        setattr(cls, f"_{name}__INSTANCE", None)
        try:
            held.__del__()                      # 关映射、关文件
        except Exception as exc:  # noqa: BLE001
            log.debug("关闭日语词典失败：%s", exc)
    gc.collect()


def remove() -> None:
    """删掉词典（含没下完的半截包）；之后可以重新下载。"""
    global _tokenizer, _failed
    with _lock:
        _tokenizer, _failed = None, False
        _release()
        root = folder()
        if root.exists():
            shutil.rmtree(root)
        for path in root.parent.glob(WHEEL + "*"):
            path.unlink(missing_ok=True)


def pending() -> bool:
    """装了但还没进内存：这时调 `tokenizer()` 要等几秒，界面线程别直接调。"""
    return _tokenizer is None and not _failed and installed()


def tokenizer() -> Any:
    """装好了返回分词器，否则 None。加载失败只记一次，不反复试。"""
    global _tokenizer, _failed
    with _lock:
        if _tokenizer is None and not _failed and installed():
            path = str(folder())
            if path not in sys.path:
                sys.path.append(path)
            try:
                from janome.tokenizer import Tokenizer  # type: ignore[import-not-found]

                # 内存映射：几秒就好、不霸占界面线程。mmap=False 要把 112 MB 词典在 Python
                # 里逐条解出来，实测 30 多秒、期间界面线程被 GIL 卡死几秒（打开注音页就卡）。
                # 映射会占住文件，所以 remove() 里先放掉分词器再删
                _tokenizer = Tokenizer(mmap=True)
            except Exception as exc:  # noqa: BLE001
                _failed = True
                log.warning("加载日语词典失败：%s", exc)
        return _tokenizer
