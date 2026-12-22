"""启动耗时记录：各阶段打点，界面就绪后在日志里写一行。

原生启动画面（打包版在 PyInstaller 的运行时钩子里）也要用 `process_age_ms`，
所以这里只导入很轻的模块，logging 到写日志时才导入。
"""

from __future__ import annotations

import os
import time


def process_age_ms() -> float | None:
    """本进程从创建到现在过了多久；只在 Windows 上取得到。

    用来量第一行 Python 代码之前的开销（引导程序装载、杀毒软件扫描、基础导入）。
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        pointer = ctypes.POINTER(wintypes.FILETIME)
        kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, pointer, pointer, pointer, pointer]
        created, ended, kernel, user, now = (wintypes.FILETIME() for _ in range(5))
        if not kernel32.GetProcessTimes(kernel32.GetCurrentProcess(), ctypes.byref(created),
                                        ctypes.byref(ended), ctypes.byref(kernel),
                                        ctypes.byref(user)):
            return None
        kernel32.GetSystemTimeAsFileTime(ctypes.byref(now))

        def ticks(value) -> int:                    # 单位 100 ns
            return (value.dwHighDateTime << 32) | value.dwLowDateTime

        return (ticks(now) - ticks(created)) / 10_000
    except Exception:                               # noqa: BLE001 - 量不到就不量
        return None


class BootTimer:
    def __init__(self) -> None:
        self.before_ms = process_age_ms()
        #: 原生启动画面出现时进程跑了多久（见 `winsplash`）
        self.splash_ms: float | None = None
        self._last = time.perf_counter()
        self.stages: list[tuple[str, float]] = []
        #: 上面某一段里最可能拖慢启动的几件事，单独记（和各段重叠，不加进总数）
        self.details: list[tuple[str, float | None]] = []

    def mark(self, name: str) -> None:
        """从上一个打点到现在这一段叫 `name`。"""
        now = time.perf_counter()
        self.stages.append((name, (now - self._last) * 1000))
        self._last = now

    def detail(self, name: str, ms: float | None) -> None:
        """`ms` 为 None：到报告时还没做完。"""
        self.details.append((name, ms))

    def summary(self) -> str:
        stages = list(self.stages)
        if self.before_ms is not None:
            stages.insert(0, ("进程启动到入口", self.before_ms))
        parts = "，".join(f"{name} {ms:.0f}" for name, ms in stages)
        splash = ""
        if self.splash_ms is not None:
            splash = f"（启动画面在 {self.splash_ms:.0f} ms 时出现）"
        details = "，".join(f"{name} {'没做完' if ms is None else format(ms, '.0f')}"
                           for name, ms in self.details)
        tail = f"；其中 {details}" if details else ""
        return f"启动耗时 {sum(ms for _name, ms in stages):.0f} ms{splash}：{parts}{tail}"

    def report(self) -> None:
        import logging

        logging.getLogger("boot").info("%s", self.summary())
