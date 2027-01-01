"""路径解析：配置、日志、模型、内置资源都从这里取。

三条规则：
1. 用户数据默认落在 `%LOCALAPPDATA%/LCSAY`（绿色版可用 `portable.txt` 改成 exe 旁 `data/`，
   环境变量 `LCSAY_HOME` 优先级最高）；Linux 上是 `~/.local/share/LCSAY`。
2. 模型不随 exe 发（850 MB），统一放 `数据目录/models`，首次运行时按需下载。
3. 内置资源（Silero VAD ONNX）随程序走：PyInstaller 单目录下在 `_internal`，
   onefile 下在 `sys._MEIPASS`，源码直跑时就在包内 `assets/`。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

APP_NAME = "LCSAY"
DATA_ENV = "LCSAY_HOME"


def is_frozen() -> bool:
    """是不是 PyInstaller 打包后的运行态。"""
    return bool(getattr(sys, "frozen", False))


def is_appimage() -> bool:
    """Linux 打包版：整个程序在一个只读的文件里，没法原地更新。"""
    return is_frozen() and sys.platform == "linux"


def is_onefile() -> bool:
    """单文件版：资源解压在临时目录里，而不是 exe 旁的 `_internal`。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if not is_frozen() or not meipass:
        return False
    return Path(meipass).resolve() != (exe_dir() / "_internal").resolve()


def exe_dir() -> Path:
    """可执行文件所在目录（源码直跑时是包目录）。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _ensure(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    # 老版本可能把目录的 ACL 收挂过（空 DACL），这里探一次并自动修复，
    # 否则日志/模型下载会在第二次启动时直接 PermissionError。
    from .secrets import ensure_writable

    ensure_writable(path)
    return path


def _legacy_local_root() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local)


def _migrate_legacy_home(target: Path) -> None:
    """从旧品牌目录（`%LOCALAPPDATA%/SayLine`）搬一次配置过来。

    改名之后数据目录也换了名字。不搬的话，老用户的 API key、设备选择、
    提示词全部"消失"，看起来像全新安装。这里只搬**小文件**（config.json）：
    模型目录动辄几百 MB，让用户自己决定是重新下载还是在设置里指回旧路径，
    不替他们复制一遍。
    """
    legacy = _legacy_local_root() / "SayLine"
    if target.exists() or not legacy.is_dir():
        return
    # 用到才导入：启动画面线程也要导入本模块，越轻越好
    import shutil

    target.mkdir(parents=True, exist_ok=True)
    for name in ("config.json", "portable.txt"):
        src = legacy / name
        if src.is_file():
            try:
                shutil.copy2(src, target / name)
            except OSError:
                pass


def data_root() -> Path:
    """数据根目录在哪：只算路径，不建目录、不搬旧数据（启动画面读配置用）。"""
    env = (os.environ.get(DATA_ENV) or "").strip()
    if env:
        return Path(env).expanduser()
    if (exe_dir() / "portable.txt").is_file():
        return exe_dir() / "data"
    if sys.platform == "linux":
        from .linux.paths import data_home

        return data_home() / APP_NAME
    return _legacy_local_root() / APP_NAME


def data_dir() -> Path:
    """可写的数据根目录：配置、日志、模型、历史都在这下面。"""
    target = data_root()
    if target == _legacy_local_root() / APP_NAME and not target.exists():
        _migrate_legacy_home(target)
    return _ensure(target)


def models_dir() -> Path:
    return _ensure(data_dir() / "models")


# ---------- 用户给某个模型单独指定的位置 ----------
#: 单独放一个小文件：模型模块不用读整份设置就能知道自己在哪
MODEL_DIRS_FILE = "model_dirs.json"


def custom_model_dirs() -> dict[str, str]:
    try:
        data = json.loads((data_dir() / MODEL_DIRS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, str) and v}


def model_home(key: str, default: Path, create: bool = True) -> Path:
    """这个模型的文件夹。用户指定过就用指定的，且**不替他建**：移动盘没插时
    宁可显示「没下载」，也别在原地悄悄建个空的再下一份。"""
    custom = custom_model_dirs().get(key)
    if custom:
        return Path(custom)
    return _ensure(default) if create else default


def set_model_home(key: str, folder: Path | None) -> None:
    """None = 回到默认位置。"""
    dirs = custom_model_dirs()
    if folder is None:
        dirs.pop(key, None)
    else:
        dirs[key] = str(folder)
    target = data_dir() / MODEL_DIRS_FILE
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(dirs, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, target)


def require_model_home(key: str) -> None:
    """下载前问一下：指定的文件夹不见了就直接报错。"""
    custom = custom_model_dirs().get(key)
    if custom and not Path(custom).is_dir():
        from .i18n import tr

        raise OSError(tr("模型文件夹不在：{path}（移动盘没插上？）", path=custom))


def logs_dir() -> Path:
    return _ensure(data_dir() / "logs")


def config_path() -> Path:
    return data_dir() / "config.json"


def history_path() -> Path:
    return data_dir() / "history.jsonl"


def asset_path(name: str) -> Path:
    """内置只读资源（例如 silero_vad_v4.onnx）。"""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "lcsay" / "assets" / name)
        candidates.append(Path(meipass) / "assets" / name)
    candidates.append(Path(__file__).resolve().parent / "assets" / name)
    # 单目录打包：资源可能被收进 _internal/lcsay/assets
    candidates.append(exe_dir() / "_internal" / "lcsay" / "assets" / name)
    candidates.append(exe_dir() / "lcsay" / "assets" / name)
    # 源码直跑：图标这类「仓库根 assets/」的资源不在包目录里（打包时 spec 会把它们
    # 拷进 lcsay/assets，所以只有开发态需要这一条）
    try:
        candidates.append(Path(__file__).resolve().parents[2] / "assets" / name)
    except IndexError:
        pass
    for path in candidates:
        if path.is_file():
            return path
    return candidates[-1]


def human_mb(size: int | float) -> str:
    return f"{float(size) / 1024 / 1024:.1f} MB"
