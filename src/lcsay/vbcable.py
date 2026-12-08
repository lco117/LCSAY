"""一键安装 VB-CABLE（同声传译要用的虚拟声卡）。

做法：下载官方驱动包 → 核对大小与 sha256 → 解压 → 弹管理员授权打开它**自己的**安装程序，
用户在里面点「Install Driver」。不静默安装，也不把它并进本软件的安装流程。

线路：先走本项目官网原样转存的一份（官方 readme 允许原样复制传播），不通再回官网。
两条线路的文件必须和钉死的哈希完全一致，所以镜像改不了内容。

VB-CABLE 由 VB-Audio（Vincent Burel）出品，捐赠软件：www.vb-cable.com
"""

from __future__ import annotations

import ctypes
import logging
import shutil
import threading
from pathlib import Path

from . import downloader
from .models import sha256_of
from .paths import data_dir

log = logging.getLogger("vbcable")

PACK = "VBCABLE_Driver_Pack46.zip"
SIZE = 1324680
SHA256 = "bc44e8974191a5a2427d6c979e2dab08dbb09925f3f435dfa2f0ba3e45b6eb90"
ROUTES = (
    f"https://lcsay.lamacoco.live/files/vbcable/{PACK}",
    f"https://download.vb-audio.com/Download_CABLE/{PACK}",
)
SETUP = "VBCABLE_Setup_x64.exe"
HOME_URL = "https://vb-audio.com/Cable/"
#: 解压后不到 4 MB；上限留宽一点，防的是压缩炸弹
_MAX_EXTRACT = 64 * 1024 * 1024

_SW_SHOWNORMAL = 1
_ERROR_CANCELLED = 1223


class SetupCancelled(Exception):
    """用户在管理员授权窗口点了「否」。"""


def folder() -> Path:
    return data_dir() / "runtime" / "vbcable"


def fetch(progress: downloader.Progress | None = None,
          cancel: threading.Event | None = None) -> Path:
    """下载（下过且哈希对得上就不再下）并重新解压，返回安装程序的路径。

    每次都从核对过的压缩包重新解压：要以管理员身份运行的东西，不信任上次留在硬盘上的。
    """
    root = folder()
    root.mkdir(parents=True, exist_ok=True)
    archive = root / PACK
    if archive.is_file() and sha256_of(archive) != SHA256:
        archive.unlink()
    if not archive.is_file():
        downloader.download_file(list(ROUTES), archive, size=SIZE, sha256=SHA256,
                                 progress=progress, cancel=cancel)
    unpacked = root / PACK.removesuffix(".zip")
    shutil.rmtree(unpacked, ignore_errors=True)
    downloader.safe_extract(archive, unpacked, max_total_bytes=_MAX_EXTRACT)
    setup = unpacked / SETUP
    if not setup.is_file():
        raise OSError(f"驱动包里没有 {SETUP}")
    return setup


def launch(setup: Path) -> None:
    """以管理员身份打开安装程序（会弹 UAC）。用户点「否」抛 `SetupCancelled`。"""
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    run = shell.ShellExecuteW
    run.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                    ctypes.c_wchar_p, ctypes.c_int]
    run.restype = ctypes.c_void_p
    result = int(run(None, "runas", str(setup), None, str(setup.parent), _SW_SHOWNORMAL) or 0)
    if result > 32:
        log.info("已打开 VB-CABLE 安装程序")
        return
    error = ctypes.get_last_error()
    if error == _ERROR_CANCELLED or result == 5:
        raise SetupCancelled()
    raise OSError(f"打不开安装程序（{result}/{error}）")
