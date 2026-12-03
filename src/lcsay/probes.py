"""链路状态探测：OSC 对面在不在、识别模型、麦克风、翻译端点。

判定是纯函数（喂什么判什么，好单测）；要问系统的 UDP 端口归属单独放，只读查询：
不占端口、不发包。
"""

from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Mapping
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from .audio import match_input_device
from .i18n import tr

log = logging.getLogger("probes")

OK, WARN, BAD = "ok", "warn", "bad"
VRCHAT_EXE = "vrchat.exe"
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "")


@dataclass(frozen=True)
class Probe:
    level: str
    reason: str


def udp_port_owners(port: int) -> set[int] | None:
    """本机哪些进程绑着这个 UDP 端口（IPv4 与 IPv6）。查不了返回 None。"""
    if sys.platform != "win32":
        return None
    # (地址族, 行长度, 端口偏移, PID 偏移)：MIB_UDPROW_OWNER_PID / MIB_UDP6ROW_OWNER_PID
    layouts = ((2, 12, 4, 8), (23, 28, 20, 24))
    owner_pid_table, insufficient = 1, 122
    owners: set[int] = set()
    try:
        query = ctypes.WinDLL("iphlpapi").GetExtendedUdpTable
        for family, row_size, port_at, pid_at in layouts:
            size = wintypes.DWORD(0)
            query(None, ctypes.byref(size), False, family, owner_pid_table, 0)
            for _ in range(4):                    # 两次调用之间表可能变长
                buf = ctypes.create_string_buffer(max(4, size.value))
                code = query(buf, ctypes.byref(size), False, family, owner_pid_table, 0)
                if code != insufficient:
                    break
            if code != 0:
                return None
            raw = buf.raw
            for index in range(int.from_bytes(raw[:4], "little")):
                base = 4 + index * row_size
                # 端口是网络字节序，放在 DWORD 的低两字节
                if int.from_bytes(raw[base + port_at:base + port_at + 2], "big") == port:
                    owners.add(int.from_bytes(raw[base + pid_at:base + pid_at + 4], "little"))
    except Exception as exc:                      # noqa: BLE001 - 探测失败只是少一个提示
        log.debug("查询 UDP 端口归属失败：%s", exc)
        return None
    return owners


def osc_probe(enabled: bool, host: str, port: int, processes: Mapping[int, str],
              owners: set[int] | None) -> Probe:
    """`processes`：PID → 可执行文件名（小写）；`owners`：绑着 `port` 的 PID。"""
    if not enabled:
        return Probe(BAD, tr("OSC 输出已关闭"))
    if (host or "").strip().lower() not in LOCAL_HOSTS:
        return Probe(WARN, tr("发往 {host}:{port}，不是本机，无法确认对方在不在",
                              host=host, port=port))
    vrchat = {pid for pid, name in processes.items() if name == VRCHAT_EXE}
    if not vrchat:
        return Probe(BAD, tr("没检测到 VRChat 在运行"))
    if owners is None:
        return Probe(WARN, tr("VRChat 在运行，但查不到 {port} 端口的状态", port=port))
    if vrchat & owners:
        return Probe(OK, tr("VRChat 在运行，正在 {port} 端口接收", port=port))
    if owners:
        names = ", ".join(sorted({processes.get(pid) or str(pid) for pid in owners}))
        return Probe(WARN, tr("{port} 端口由别的程序接收：{name}", port=port, name=names))
    return Probe(WARN, tr("VRChat 在运行，但 {port} 端口没人接收（检查游戏里的 OSC 开关）",
                          port=port))


def asr_probe(loaded: bool, loading: bool, error: str, present: bool,
              backend: str = "") -> Probe:
    if loading:
        return Probe(WARN, tr("正在加载识别模型…"))
    if loaded:
        return Probe(OK, tr("识别模型已加载（{backend}）", backend=backend or "—"))
    if error:
        return Probe(BAD, tr(error))
    if present:
        return Probe(WARN, tr("识别模型已下载，还没加载"))
    return Probe(BAD, tr("识别模型还没下载"))


def mic_probe(devices: list[dict], index: int | None, name: str, hostapi: str,
              error: str = "") -> Probe:
    """`error`：当前这个设备上一次打开失败 / 录音中断流的说明。"""
    if not devices:
        return Probe(BAD, tr("没有找到输入设备"))
    if error:
        return Probe(BAD, tr(error))
    chosen, found = match_input_device(devices, index, name, hostapi)
    if chosen is not None and not any(d["index"] == chosen for d in devices):
        found = False
    if not found:
        return Probe(WARN, tr("找不到选定的麦克风，会改用系统默认设备"))
    if chosen is None:
        default = next((d for d in devices if d.get("default")), None)
        label = str(default["name"]) if default else "—"
        return Probe(OK, tr("系统默认设备：{name}", name=label))
    return Probe(OK, next(str(d["name"]) for d in devices if d["index"] == chosen))


def check_translator(settings: Any, timeout: float = 8.0) -> Probe:
    """连一次当前翻译端点（不带任何文本）。"""
    from .translator import build_translator

    translator = None
    try:
        translator = build_translator(settings)
        check = getattr(translator, "check", None)
        if callable(check):
            return Probe(OK, str(check(timeout)))
        if translator.warmup(timeout) < 0:
            return Probe(BAD, tr("连不上翻译端点"))
        return Probe(OK, tr("翻译端点连得上"))
    except Exception as exc:                      # noqa: BLE001 - 错误本身就是要显示的状态
        return Probe(BAD, str(exc))
    finally:
        if translator is not None:
            translator.close()
