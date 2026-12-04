"""按住说话：按下开始，松开结束。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from ..engine import PHASE_FINALIZING, PHASE_LOADING, EngineError

log = logging.getLogger("ui.hold")

RETRY_S = 0.1


class HoldToTalk:
    """开始和结束都在同一条后台线程里按顺序做：松得比启动快也不会漏掉结束。"""

    def __init__(self, engine, post: Callable[[str, dict], None]) -> None:
        self.engine, self.post = engine, post
        self._lock = threading.Lock()
        self._changed = threading.Event()
        self._held = False
        self._thread: threading.Thread | None = None

    def set(self, down: bool) -> None:
        with self._lock:
            if down == self._held:
                return
            self._held = down
            self._changed.set()
            if down and self._thread is None:
                self._thread = threading.Thread(target=self._run, name="hold-talk",
                                                daemon=True)
                self._thread.start()

    def _run(self) -> None:
        started = False
        while True:
            with self._lock:
                held = self._held
                self._changed.clear()
                if not held and not started:
                    self._thread = None
                    return
            try:
                if held and not started:
                    if self.engine.phase in (PHASE_FINALIZING, PHASE_LOADING):
                        self._changed.wait(RETRY_S)      # 上一句还在收尾：按着就等
                        continue
                    result = self.engine.begin()
                    started = bool(result.get("ok"))
                    if not started:
                        self._changed.wait(RETRY_S)
                        continue
                elif not held:
                    self.engine.end()
                    started = False
                    continue
            except EngineError as exc:
                self.post("error", {"message": str(exc)})
                self.post("need_model", {})
                self._give_up()
                return
            except Exception as exc:
                log.exception("按住说话失败")
                self.post("error", {"message": f"启动失败：{exc}"})
                self._give_up()
                return
            self._changed.wait()

    def _give_up(self) -> None:
        with self._lock:
            self._held, self._thread = False, None
