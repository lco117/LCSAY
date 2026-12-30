"""找出某段时间里拍的 VRChat 照片。只读：看文件名里的时刻和大小，不改、不搬、不上传。

VRChat 把照片存在「图片\\VRChat\\2026-12」这样按月分的文件夹里，用户也可以在它的
config.json 里换地方、关掉分月。按 F12 截的图归 Steam 管，存在 Steam 自己的文件夹里，
每个游戏一个子文件夹；只看 VRChat 那一个，而且要用户另外打开。
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from pathlib import Path

from .vrchat_log import log_dir

log = logging.getLogger("vrchat_photos")

#: VRChat_2026-12-25_01-11-03.687_1920x1080.png；多图层照片后面还跟着 _Player 之类的字
_NAME = re.compile(r"^VRChat_(\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d)\.(\d{3})_(\d+)x(\d+)"
                   r".*\.(?:png|jpe?g)$", re.IGNORECASE)

#: 20261225200619_1.jpg；同一秒里截了几张，后面的数字往上加
_STEAM_NAME = re.compile(r"^(\d{14})_(\d+)\.jpe?g$", re.IGNORECASE)
#: VRChat 在 Steam 里的游戏编号
STEAM_APP = "438100"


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
    if sys.platform == "linux":
        from .linux.paths import vrchat_photo_dir

        return vrchat_photo_dir(chosen, pictures)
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


def steam_dirs(steam: Path | None = None) -> list[Path]:
    """Steam 里存 VRChat 截图的文件夹，每个登录过的 Steam 账号一个；没装 Steam 就是空的。"""
    if steam is None and sys.platform == "linux":
        from .linux.paths import steam_homes

        return [folder for home in steam_homes() for folder in steam_dirs(home)]
    if steam is None:
        if sys.platform != "win32":
            return []
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                steam = Path(str(winreg.QueryValueEx(key, "SteamPath")[0]))
        except OSError:
            return []
    try:
        found = [user / "760" / "remote" / STEAM_APP / "screenshots"
                 for user in (steam / "userdata").iterdir()]
        return sorted(folder for folder in found if folder.is_dir())
    except OSError:
        return []


def read_steam_name(path: Path) -> Photo | None:
    """文件名里没有大小，先记 0，真要显示时再读（见 `SteamBook`）。"""
    found = _STEAM_NAME.match(path.name)
    if found is None:
        return None
    try:
        ts = time.mktime(time.strptime(found[1], "%Y%m%d%H%M%S"))
    except (ValueError, OverflowError):
        return None
    return Photo(ts + min(int(found[2]), 999) / 1000, path, 0, 0)


def jpeg_size(path: Path) -> tuple[int, int] | None:
    """只读文件头里的宽和高；不是完整的 JPEG 返回 None。"""
    try:
        with path.open("rb") as file:
            if file.read(2) != b"\xff\xd8":
                return None
            while True:
                head = file.read(4)
                if len(head) < 4 or head[0] != 0xFF:
                    return None
                if 0xC0 <= head[1] <= 0xCF and head[1] not in (0xC4, 0xC8, 0xCC):
                    size = file.read(5)
                    height, width = int.from_bytes(size[1:3]), int.from_bytes(size[3:5])
                    return (width, height) if width and height else None
                file.seek(int.from_bytes(head[2:4]) - 2, 1)
    except (OSError, ValueError):
        return None


class PhotoBook:
    """按时间查照片。文件夹没变过就不重读（文件夹里多了文件，它的修改时间会变）。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        #: 文件夹 → 修改时间、照片（按时间排好）、各张的时刻（二分查找用）
        self._known: dict[Path, tuple[int, list[Photo], list[float]]] = {}

    def _read(self, path: Path) -> Photo | None:
        return read_name(path)

    def _folders(self, start: float, stop: float) -> list[Path]:
        folders = [self.root]                           # 关了分月的都在最外面
        year, month = time.localtime(start)[:2]
        last = time.localtime(stop)[:2]
        while (year, month) <= last:
            folders.append(self.root / f"{year:04d}-{month:02d}")
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        return folders

    def _folder(self, folder: Path) -> tuple[list[Photo], list[float]]:
        try:
            changed = folder.stat().st_mtime_ns
        except OSError:                                 # 那个月没拍过
            return [], []
        cached = self._known.get(folder)
        if cached is not None and cached[0] == changed:
            return cached[1], cached[2]
        try:
            found = [p for p in map(self._read, folder.iterdir()) if p is not None]
        except OSError as exc:
            log.info("读不了照片文件夹：%s", exc)
            return [], []
        found.sort(key=lambda p: p.ts)
        times = [p.ts for p in found]
        self._known[folder] = (changed, found, times)
        return found, times

    def between(self, start: float, stop: float) -> list[Photo]:
        """`start`～`stop` 之间拍的，按时间排好。"""
        out: list[Photo] = []
        for folder in self._folders(start, stop):
            shots, times = self._folder(folder)
            out += shots[bisect_left(times, start):bisect_right(times, stop)]
        return sorted(out, key=lambda p: p.ts)


class SteamBook(PhotoBook):
    """Steam 按 F12 截的 VRChat 图。`folders`：每个 Steam 账号一个。"""

    def __init__(self, folders: list[Path]) -> None:
        super().__init__(folders[0] if folders else Path())
        self.folders = folders
        self._sizes: dict[Path, tuple[int, int] | None] = {}

    def _read(self, path: Path) -> Photo | None:
        return read_steam_name(path)

    def _folders(self, start: float, stop: float) -> list[Path]:
        return self.folders

    def between(self, start: float, stop: float) -> list[Photo]:
        out: list[Photo] = []
        for shot in super().between(start, stop):
            if shot.path not in self._sizes:
                self._sizes[shot.path] = jpeg_size(shot.path)
            size = self._sizes[shot.path]
            if size is not None:
                out.append(Photo(shot.ts, shot.path, *size))
        return out
