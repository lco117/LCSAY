"""找出某段时间里拍的 VRChat 照片。只读：看文件名里的时刻和大小，不改、不搬、不上传。

VRChat 把照片存在「图片\\VRChat\\2026-12」这样按月分的文件夹里，用户也可以在它的
config.json 里换地方、关掉分月。
"""

from __future__ import annotations

import json
import logging
import re
import time
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from pathlib import Path

from .vrchat_log import log_dir

log = logging.getLogger("vrchat_photos")

#: VRChat_2026-12-25_01-11-03.687_1920x1080.png；多图层照片后面还跟着 _Player 之类的字
_NAME = re.compile(r"^VRChat_(\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d)\.(\d{3})_(\d+)x(\d+)"
                   r".*\.(?:png|jpe?g)$", re.IGNORECASE)


@dataclass(frozen=True)
class Photo:
    ts: float
    path: Path
    width: int
    height: int


def photo_dir(pictures: Path) -> Path:
    """VRChat 的照片文件夹。`pictures` 是系统的「图片」文件夹。"""
    try:
        config = json.loads((log_dir() / "config.json").read_text(encoding="utf-8"))
        chosen = str(config.get("picture_output_folder") or "").strip()
    except (OSError, ValueError, AttributeError):       # 没有这个文件是常态
        chosen = ""
    return Path(chosen) if chosen else pictures / "VRChat"


def read_name(path: Path) -> Photo | None:
    found = _NAME.match(path.name)
    if found is None:
        return None
    moment, milli, width, height = found.groups()
    try:
        ts = time.mktime(time.strptime(moment, "%Y-%m-%d_%H-%M-%S"))
    except (ValueError, OverflowError):
        return None
    if not (int(width) and int(height)):
        return None
    return Photo(ts + int(milli) / 1000, path, int(width), int(height))


class PhotoBook:
    """按时间查照片。文件夹没变过就不重读（文件夹里多了文件，它的修改时间会变）。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        #: 文件夹 → 修改时间、照片（按时间排好）、各张的时刻（二分查找用）
        self._known: dict[Path, tuple[int, list[Photo], list[float]]] = {}

    def _folder(self, folder: Path) -> tuple[list[Photo], list[float]]:
        try:
            changed = folder.stat().st_mtime_ns
        except OSError:                                 # 那个月没拍过
            return [], []
        cached = self._known.get(folder)
        if cached is not None and cached[0] == changed:
            return cached[1], cached[2]
        try:
            found = [p for p in map(read_name, folder.iterdir()) if p is not None]
        except OSError as exc:
            log.info("读不了照片文件夹：%s", exc)
            return [], []
        found.sort(key=lambda p: p.ts)
        times = [p.ts for p in found]
        self._known[folder] = (changed, found, times)
        return found, times

    def between(self, start: float, stop: float) -> list[Photo]:
        """`start`～`stop` 之间拍的，按时间排好。"""
        folders = [self.root]                           # 关了分月的都在最外面
        year, month = time.localtime(start)[:2]
        last = time.localtime(stop)[:2]
        while (year, month) <= last:
            folders.append(self.root / f"{year:04d}-{month:02d}")
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        out: list[Photo] = []
        for folder in folders:
            shots, times = self._folder(folder)
            out += shots[bisect_left(times, start):bisect_right(times, stop)]
        return sorted(out, key=lambda p: p.ts)
