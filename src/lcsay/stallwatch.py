"""「界面卡住了」的留证：界面线程超过几秒没动，把所有线程的调用栈写到日志目录。

不碰界面库。
"""

from __future__ import annotations

import faulthandler
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger("stallwatch")

#: 界面线程这么久没动一下，算卡住
STALL_S = 8.0
KEEP_DUMPS = 5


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
