"""内存吃紧时的自保，和「界面卡住了」的留证。

内存快满时 Windows 会把各个程序的内存换到硬盘上，一切都慢下来；这时再塞更多活
（边说边翻、实时上屏的额外翻译请求）只会越拖越糟。这里只做三件事：

1. 看系统内存，吃紧就通知外面暂停可有可无的活，缓过来再恢复（带迟滞，不来回抖）；
2. 吃紧的一刻把自己能还的内存还掉（垃圾回收 + 缩小工作集）；
3. 界面线程超过几秒没动，把所有线程的调用栈写到日志目录，下次才查得出卡在哪。

不碰界面库：外面把「怎么通知用户」「怎么暂停」传进来。
"""

from __future__ import annotations

import faulthandler
import gc
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger("memguard")

#: 占用比例到这个值，或空闲内存少于 MIN_FREE_GB，算吃紧
HIGH = 0.92
#: 降到这个比例以下、且空闲内存回到 RESUME_FREE_GB 以上，才算缓过来（迟滞）
LOW = 0.88
MIN_FREE_GB = 1.0
RESUME_FREE_GB = 1.5
POLL_S = 3.0
#: 界面线程这么久没动一下，算卡住
STALL_S = 8.0
KEEP_DUMPS = 5


def read_memory() -> tuple[float, float] | None:
    """(占用比例, 空闲 GB)；读不到返回 None。"""
    try:
        from .board_sources import memory

        got = memory()
    except Exception:  # noqa: BLE001
        return None
    if got is None:
        return None
    ratio, used_gb, total_gb = got
    return ratio, max(0.0, total_gb - used_gb)


def is_tight(ratio: float, free_gb: float, was_tight: bool) -> bool:
    if was_tight:
        return not (ratio < LOW and free_gb >= RESUME_FREE_GB)
    return ratio >= HIGH or free_gb < MIN_FREE_GB


def give_back_memory() -> None:
    """把自己手里用不着的内存还给系统。"""
    gc.collect()
    try:
        import ctypes

        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        ctypes.windll.psapi.EmptyWorkingSet(ctypes.c_void_p(kernel.GetCurrentProcess()))
    except Exception:  # noqa: BLE001
        pass


class MemoryGuard:
    def __init__(self, on_change: Callable[[bool, float, float], None],
                 read: Callable[[], tuple[float, float] | None] = read_memory,
                 interval: float = POLL_S) -> None:
        self._on_change = on_change
        self._read = read
        self._interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.tight = False

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="memguard", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def check(self) -> None:
        got = self._read()
        if got is None:
            return
        ratio, free = got
        now = is_tight(ratio, free, self.tight)
        if now == self.tight:
            return
        self.tight = now
        log.warning("系统内存%s：占用 %.0f%%，空闲 %.1f GB", "吃紧" if now else "缓过来了",
                    ratio * 100, free)
        if now:
            give_back_memory()
        try:
            self._on_change(now, ratio, free)
        except Exception as exc:  # noqa: BLE001
            log.info("内存状态回调出错：%r", exc)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.check()
            except Exception as exc:  # noqa: BLE001
                log.info("内存检查出错：%r", exc)


class StallWatch:
    """界面线程定时 `beat()`；这边发现太久没动，就把所有线程的栈写下来（每次卡住只写一份）。"""

    def __init__(self, folder: Callable[[], Path], threshold: float = STALL_S,
                 interval: float = 1.0) -> None:
        self._folder = folder
        self.threshold = threshold
        self._interval = interval
        self._beat = time.monotonic()
        self._dumped = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def beat(self) -> None:
        self._beat = time.monotonic()
        self._dumped = False

    def start(self) -> None:
        if self._thread is None:
            self._beat = time.monotonic()
            self._thread = threading.Thread(target=self._run, name="stallwatch", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def check(self) -> Path | None:
        stalled = time.monotonic() - self._beat
        if stalled < self.threshold or self._dumped:
            return None
        self._dumped = True
        try:
            folder = self._folder()
            path = folder / time.strftime("stall-%Y%m%d-%H%M%S.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(f"界面线程已有 {stalled:.1f} 秒没有响应；下面是此刻所有线程的调用栈：\n\n")
                fh.flush()
                faulthandler.dump_traceback(file=fh, all_threads=True)
            log.warning("界面卡住 %.1f 秒，线程栈已写入 %s", stalled, path.name)
            for old in sorted(folder.glob("stall-*.txt"))[:-KEEP_DUMPS]:
                old.unlink(missing_ok=True)
            return path
        except Exception as exc:  # noqa: BLE001
            log.info("写线程栈失败：%r", exc)
            return None

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self.check()
