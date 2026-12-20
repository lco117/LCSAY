"""插件运行时的零件：每个插件一个工作线程（含定时器）、限频、OSC 发送、快捷键。

同一个插件的所有回调都在它自己的线程里一个一个执行：插件作者不用加锁，
某个插件慢了也只拖慢它自己。
"""

from __future__ import annotations

import heapq
import itertools
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

log = logging.getLogger("plugins")

QUEUE_MAX = 200
#: 定时器最短间隔，免得写错一个 0 就把线程占满
MIN_INTERVAL_S = 0.1


class Timer:
    """`api.every()` / `api.after()` 的返回值；`cancel()` 之后不再触发。"""

    def __init__(self, fn: Callable[[], Any], interval: float | None) -> None:
        self.fn = fn
        self.interval = interval
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class Worker:
    """一个插件的工作线程。`start()` 之前就可以排活，开始后再执行。"""

    def __init__(self, name: str, logger: logging.Logger) -> None:
        self._log = logger
        self._cond = threading.Condition()
        self._jobs: deque[tuple[Callable[..., Any] | None, Any]] = deque()
        self._latest: dict[Any, tuple[Callable[..., Any], tuple]] = {}
        self._timers: list[tuple[float, int, Timer]] = []
        self._order = itertools.count()
        self._stopped = False
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """不等正在跑的那个回调：它可能在联网，也可能就是它自己调的停止。"""
        with self._cond:
            self._stopped = True
            self._jobs.clear()
            self._latest.clear()
            self._timers.clear()
            self._cond.notify()

    def post(self, fn: Callable[..., Any], *args: Any, latest: Any = None) -> bool:
        """排一个回调；积压满了返回 False。

        给了 `latest` 的，同一个键还没轮到时只换成新的参数（滑杆那样连续变的值）。
        """
        with self._cond:
            if self._stopped:
                return False
            if latest is not None and latest in self._latest:
                self._latest[latest] = (fn, args)
                return True
            if len(self._jobs) >= QUEUE_MAX:
                return False
            if latest is None:
                self._jobs.append((fn, args))
            else:
                self._latest[latest] = (fn, args)
                self._jobs.append((None, latest))
            self._cond.notify()
            return True

    def schedule(self, delay: float, fn: Callable[[], Any], repeat: bool = False) -> Timer:
        delay = max(MIN_INTERVAL_S, float(delay))
        timer = Timer(fn, delay if repeat else None)
        self._push(timer, delay)
        return timer

    def _push(self, timer: Timer, delay: float) -> None:
        with self._cond:
            if not self._stopped:
                heapq.heappush(self._timers,
                               (time.monotonic() + delay, next(self._order), timer))
                self._cond.notify()

    def _call(self, fn: Callable[..., Any], args: tuple = ()) -> None:
        try:
            fn(*args)
        except Exception:                       # noqa: BLE001
            self._log.warning("插件的回调出错", exc_info=True)

    def _run(self) -> None:
        while True:
            timer: Timer | None = None
            job: tuple[Callable[..., Any], tuple] | None = None
            with self._cond:
                while not self._stopped and not self._jobs and not self._due():
                    self._cond.wait(self._timers[0][0] - time.monotonic()
                                    if self._timers else None)
                if self._stopped:
                    return
                # 每轮各取一个：定时器再密也饿不着事件，反过来也一样
                if self._due():
                    timer = heapq.heappop(self._timers)[2]
                if self._jobs:
                    fn, args = self._jobs.popleft()
                    job = self._latest.pop(args) if fn is None else (fn, args)
            if timer is not None and not timer.cancelled:
                self._call(timer.fn)
                if timer.interval is not None and not timer.cancelled:
                    self._push(timer, timer.interval)
            if job is not None and not self._stopped:
                self._call(*job)

    def _due(self) -> bool:
        return bool(self._timers) and self._timers[0][0] <= time.monotonic()


class Bucket:
    """限频：平均每秒 `rate` 次，最多一口气 `burst` 次。"""

    def __init__(self, rate: float, burst: int) -> None:
        self.rate, self.burst = rate, float(burst)
        self._left, self._at = float(burst), time.monotonic()
        self._lock = threading.Lock()

    def take(self) -> bool:
        with self._lock:
            now = time.monotonic()
            self._left = min(self.burst, self._left + (now - self._at) * self.rate)
            self._at = now
            if self._left < 1:
                return False
            self._left -= 1
            return True


def check_address(address: str, pattern: bool = False) -> str:
    """OSC 地址合不合规；`pattern` 时末尾允许一个 *。不合规抛 ValueError。"""
    address = str(address)
    body = address[:-1] if pattern and address.endswith("*") else address
    if not body.startswith("/") or any(c in body for c in " #*,?[]{}"):
        raise ValueError(f"OSC 地址不合规：{address[:80]}")
    return address


class OscOut:
    """往 VRChat 发 OSC。聊天框归翻译管，这里不让碰（“正在输入”指示 /chatbox/typing 除外）。"""

    def __init__(self, target: Callable[[], tuple[str, int]]) -> None:
        self._target = target
        self._at: tuple[str, int] | None = None
        self._client: Any = None
        self._lock = threading.Lock()

    def send(self, address: str, value: Any) -> bool:
        check_address(address)
        if (address.lower() + "/").startswith("/chatbox/") and address.lower() != "/chatbox/typing":
            raise ValueError("气泡请用 show_bubble() 或 say()，不能直接发 /chatbox")
        for item in value if isinstance(value, (list, tuple)) else (value,):
            if not isinstance(item, (bool, int, float, str)):
                raise ValueError("OSC 的值只能是布尔、整数、小数、文字，或它们的列表")
        try:
            with self._lock:
                target = self._target()
                if self._client is None or target != self._at:
                    from pythonosc.udp_client import SimpleUDPClient

                    self._client, self._at = SimpleUDPClient(*target), target
                self._client.send_message(address, value)
        except Exception as exc:                # noqa: BLE001 - 发不出去不该弄坏插件
            log.debug("插件的 OSC 没发出去：%s", exc)
            return False
        return True


class Hotkey:
    """`api.hotkey()` 的返回值：`ok` 注册上了没有，`error` 是没注册上的原因。"""

    def __init__(self, spec: str, fire: Callable[[], Any]) -> None:
        self.spec = ""
        self.error = ""
        self._listener: Any = None
        if not str(spec or "").strip():          # 用户没设：安静地什么都不做
            return
        from .hotkey import HotkeyListener, bare_key_allowed, canonical
        from .i18n import tr

        self.spec = canonical(str(spec))
        if "+" not in self.spec and not bare_key_allowed(self.spec):
            self.error = tr("单个按键只能用 F1–F24 和鼠标侧键，其他键要带 Ctrl / Alt / Shift")
            return
        try:
            listener = HotkeyListener(self.spec, fire)
            listener.start()
            listener.wait_ready()
        except Exception as exc:                # noqa: BLE001 - 被占用、写法不对都说给用户
            self.error = str(exc)
        else:
            self._listener = listener

    @property
    def ok(self) -> bool:
        return self._listener is not None

    def cancel(self) -> None:
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.stop()
