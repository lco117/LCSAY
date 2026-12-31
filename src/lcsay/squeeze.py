"""在后台压缩旧录音：能暂停、继续、停止，知道进度和大概还要多久。不依赖界面。

每句之间都歇一会儿，平时最多占半个核；正在用麦克风或扬声器通道时再慢一半，
不和识别、游戏抢。界面自己定时来读进度，这里不往界面发事件。
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable
from typing import Any

from .history_store import HistoryStore, Squeezed
from .i18n import tr

log = logging.getLogger("history")

#: 估剩余时间看最近多少句：快慢变了（开始说话、开了游戏）能跟上，又不会乱跳
RECENT = 150
#: 干满这么多秒才报剩余时间，太早估不准
WARM_S = 3.0
#: 干 1 份活歇几份：平时、正在用的时候
REST, REST_BUSY = 1.0, 3.0


class SqueezeTask:
    def __init__(self, store: HistoryStore, fmt: str,
                 busy: Callable[[], bool] = lambda: False,
                 hold: Callable[[], bool] = lambda: False) -> None:
        """`busy`：正在用识别，放慢；`hold`：先等等（正在导出导入）。"""
        self.fmt = fmt
        self._store, self._busy, self._hold = store, busy, hold
        self.count, self.total, _seconds = store.squeezable(fmt)
        self.handled = 0                         # 处理过的原文件字节数
        self.result: Squeezed | None = None      # 有值 = 结束了
        self.error = ""
        self._go = threading.Event()
        self._go.set()
        self._stop = threading.Event()
        self._recent: deque[tuple[int, float]] = deque(maxlen=RECENT)
        self._spent = 0.0
        self._thread = threading.Thread(target=self._work, name="squeeze", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    @property
    def finished(self) -> bool:
        return self.result is not None

    @property
    def paused(self) -> bool:
        return not self._go.is_set()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def pause(self) -> None:
        self._go.clear()

    def resume(self) -> None:
        self._go.set()

    def stop(self) -> None:
        self._stop.set()

    def fraction(self) -> float:
        return min(1.0, self.handled / self.total) if self.total else 0.0

    def remaining(self) -> float | None:
        """大概还要多少秒；暂停的时间不算。None = 还估不出来。"""
        recent = list(self._recent)
        done, spent = sum(b for b, _s in recent), sum(s for _b, s in recent)
        if self._spent < WARM_S or done <= 0:
            return None
        return max(0, self.total - self.handled) * spent / done

    # ---------- 工作线程 ----------
    def _pace(self, size: int, worked: float) -> None:
        """压完一句：记账、歇一会儿，暂停着就等。"""
        rest = min(worked, 0.2) * (REST_BUSY if self._busy() else REST)
        self._recent.append((size, worked + rest))
        self._spent += worked + rest
        self.handled += size
        self._stop.wait(rest)

    def _cancelled(self) -> bool:
        while not self._stop.is_set() and (self.paused or self._hold()):
            self._stop.wait(0.1)
        return self._stop.is_set()

    def _work(self) -> None:
        out = Squeezed()
        try:
            self._store.squeeze(self.fmt, self._pace, self._cancelled, out)
        except Exception as exc:
            log.warning("压缩旧录音中断：%s", exc, exc_info=True)
            self.error = str(exc) or type(exc).__name__
        self.result = out
        log.info("压缩旧录音（%s）：压了 %d 句，省下 %.1f MB，%d 句没动%s", self.fmt, out.done,
                 out.freed / 1e6, out.kept, "，中途停止" if out.cancelled else "")


def left_text(seconds: float | None) -> str:
    if seconds is None:
        return tr("正在估算剩余时间")
    if seconds < 60:
        return tr("还要不到 1 分钟")
    minutes = round(seconds / 60)
    if minutes < 60:
        return tr("大约还要 {n} 分钟", n=minutes)
    return tr("大约还要 {h} 小时 {m} 分钟", h=minutes // 60, m=minutes % 60)


def is_busy(engine: Any) -> bool:
    """正在录音或听别人说话。"""
    if engine is None:
        return False
    active = getattr(engine, "speaker_active", None)
    return getattr(engine, "phase", "") == "recording" or bool(callable(active) and active())
