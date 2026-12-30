"""SteamVR 在不在、我们连不连得上。只查进程表与进程令牌，不加载 openvr。

连接前必须先查：用 `VRApplication_Overlay` 初始化时 SteamVR 没开会被**拉起来**，
而这个程序只应该跟着已经开着的 SteamVR 走。

另一个只能提前查的情况：SteamVR（连同 Steam）以管理员身份运行、本程序是普通权限时，
OpenVR 只回一句含糊的「没有服务进程」。
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Mapping
from ctypes import wintypes

from ..hotkey import process_table

SERVER_EXE = "vrserver.exe"

ABSENT = "absent"              # SteamVR 没开
READY = "ready"                # 开着，可以连
ELEVATED = "elevated"          # 开着，但权限比我们高
UNSUPPORTED = "unsupported"    # 这个系统上还没做：画面靠 D3D11 传给 SteamVR

_QUERY_LIMITED = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION = 20
_ACCESS_DENIED = 5


def find_server(processes: Mapping[int, str] | None = None) -> int | None:
    """vrserver 的 PID；没在运行返回 None。"""
    table = process_table() if processes is None else processes
    for pid, name in table.items():
        if name == SERVER_EXE:
            return pid
    return None


def is_elevated(pid: int) -> bool | None:
    """进程是否以管理员身份运行。查不出来返回 None。

    普通权限打开高权限进程的令牌会被拒绝访问 —— 这本身就是答案。
    """
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.HANDLE)]
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    process = kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
    if not process:
        return True if ctypes.get_last_error() == _ACCESS_DENIED else None
    token = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
            return True if ctypes.get_last_error() == _ACCESS_DENIED else None
        value, size = wintypes.DWORD(0), wintypes.DWORD(0)
        if not advapi32.GetTokenInformation(token, _TOKEN_ELEVATION, ctypes.byref(value),
                                            ctypes.sizeof(value), ctypes.byref(size)):
            return None
        return bool(value.value)
    finally:
        if token:
            kernel32.CloseHandle(token)
        kernel32.CloseHandle(process)


def self_elevated() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:                           # noqa: BLE001
        return False


def server_state() -> str:
    if sys.platform != "win32":
        return UNSUPPORTED
    pid = find_server()
    if pid is None:
        return ABSENT
    if not self_elevated() and is_elevated(pid):
        return ELEVATED
    return READY
