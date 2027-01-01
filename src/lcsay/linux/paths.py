"""Linux 上的文件夹：自己的数据目录、Steam，以及 VRChat 在 Proton 里的那个「C 盘」。"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path, PureWindowsPath

VRCHAT_APP = "438100"

#: Steam 可能装在哪（相对用户目录）：普通安装、旧的符号链接、Flatpak、Snap
_STEAM_HOMES = (
    ".local/share/Steam",
    ".steam/steam",
    ".steam/root",
    ".var/app/com.valvesoftware.Steam/.local/share/Steam",
    ".var/app/com.valvesoftware.Steam/data/Steam",
    "snap/steam/common/.local/share/Steam",
)
_LIBRARY = re.compile(r'"path"\s+"((?:[^"\\]|\\.)*)"')


def data_home(env: Mapping[str, str] | None = None, home: Path | None = None) -> Path:
    """`$XDG_DATA_HOME`；没设或不是绝对路径（规范要求忽略）就是 `~/.local/share`。"""
    chosen = (os.environ if env is None else env).get("XDG_DATA_HOME", "").strip()
    if chosen.startswith("/"):
        return Path(chosen)
    return (home or Path.home()) / ".local" / "share"


def copy_out(source: Path, folder: Path) -> Path:
    """把文件（和它旁边的）抄到 `folder`，返回抄好的那个。内容没变就不写。"""
    folder.mkdir(parents=True, exist_ok=True)
    beside = source.parent.glob("*.json") if source.suffix == ".json" else [source]
    for each in beside:
        target, content = folder / each.name, each.read_bytes()
        if not target.is_file() or target.read_bytes() != content:
            target.write_bytes(content)
    return folder / source.name


def _unique(paths: Iterable[Path]) -> list[Path]:
    """去掉指向同一个地方的（`.steam/steam` 多半是符号链接），顺序不变。"""
    found: dict[str, Path] = {}
    for path in paths:
        if path.is_dir():
            found.setdefault(str(path.resolve()), path)
    return list(found.values())


def steam_homes(home: Path | None = None) -> list[Path]:
    base = home or Path.home()
    return _unique(base / part for part in _STEAM_HOMES)


def steam_libraries(home: Path | None = None) -> list[Path]:
    """每个装游戏的位置（含别的硬盘），Steam 自己的文件夹排在前面。"""
    homes = steam_homes(home)
    extra: list[Path] = []
    for steam in homes:
        try:
            text = (steam / "steamapps" / "libraryfolders.vdf").read_text(
                encoding="utf-8", errors="replace")
        except OSError:
            continue
        extra += [Path(re.sub(r"\\(.)", r"\1", raw)) for raw in _LIBRARY.findall(text)]
    return _unique([*homes, *extra])


def vrchat_prefix(home: Path | None = None) -> Path | None:
    """VRChat 的 Proton 文件夹（里面是 `drive_c`）。没装过或没开过游戏返回 None。

    换过安装位置会留下旧的，所以有几个时取日志最近动过的。
    """
    found = []
    for library in steam_libraries(home):
        prefix = library / "steamapps" / "compatdata" / VRCHAT_APP / "pfx"
        if (prefix / "drive_c").is_dir():
            try:
                stamp = vrchat_data(prefix).stat().st_mtime
            except OSError:
                stamp = 0.0
            found.append((stamp, prefix))
    return max(found, key=lambda item: item[0])[1] if found else None


def _user(prefix: Path) -> Path:
    return prefix / "drive_c" / "users" / "steamuser"


def vrchat_data(prefix: Path) -> Path:
    """VRChat 放日志和 config.json 的地方。"""
    return _user(prefix) / "AppData" / "LocalLow" / "VRChat" / "VRChat"


def vrchat_log_dir(home: Path | None = None) -> Path:
    prefix = vrchat_prefix(home)
    if prefix is None:      # 还没装：给出最常见的位置，装好以后自然就有了
        prefix = ((home or Path.home()) / _STEAM_HOMES[0] / "steamapps" / "compatdata"
                  / VRCHAT_APP / "pfx")
    return vrchat_data(prefix)


def from_wine(text: str, prefix: Path) -> Path:
    """游戏里写的 Windows 路径 → 真实路径。`Z:` 是整个 Linux，`C:` 是 `drive_c`。"""
    if text.startswith("/"):
        return Path(text)
    path = PureWindowsPath(text)
    drive, parts = path.drive.lower(), path.parts[1:] if path.anchor else path.parts
    if drive == "z:":
        return Path("/", *parts)
    if drive in ("", "c:"):
        return (prefix / "drive_c").joinpath(*parts)
    return (prefix / "dosdevices" / drive).joinpath(*parts)


def vrchat_photo_dir(chosen: str, pictures: Path, home: Path | None = None) -> Path:
    """`chosen` 是 VRChat 设置里另选的文件夹，没选是空串。"""
    prefix = vrchat_prefix(home)
    if prefix is None:
        return Path(chosen) if chosen.startswith("/") else pictures / "VRChat"
    return from_wine(chosen, prefix) if chosen else _user(prefix) / "Pictures" / "VRChat"
