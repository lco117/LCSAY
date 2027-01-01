"""正在运行的程序，从 /proc 读。"""

from __future__ import annotations

from pathlib import Path

PROC = Path("/proc")


def exe_name(cmdline: bytes, comm: str) -> str:
    """程序的文件名（小写）。

    Proton 里的游戏第一个参数是 `Z:\\...\\VRChat.exe` 这种 Windows 路径，所以两种斜杠都认。
    `comm` 最长 15 个字符，只在没有命令行时（内核线程、僵尸进程）用。
    """
    first = cmdline.split(b"\0", 1)[0].decode("utf-8", "replace").strip()
    return (first.replace("\\", "/").rsplit("/", 1)[-1] or comm.strip()).lower()


def process_table(proc: Path = PROC) -> dict[int, str]:
    """PID → 文件名（小写）。读到一半退出的进程跳过。"""
    found: dict[int, str] = {}
    try:
        entries = [entry for entry in proc.iterdir() if entry.name.isdigit()]
    except OSError:
        return found
    for entry in entries:
        try:
            name = exe_name((entry / "cmdline").read_bytes(),
                            (entry / "comm").read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if name:
            found[int(entry.name)] = name
    return found
