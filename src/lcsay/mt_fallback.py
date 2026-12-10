"""默认翻译引擎出毛病时临时换用免密钥接口。

默认引擎连续失败 `FAILS_TO_SWITCH` 次后按 `ORDER` 换备用，过 `RETRY_AFTER_S` 再试回默认。
逐句同传本来就会重试一次，所以第二次尝试就能把当句救回来。
状态是整个进程一份：各声道、各语言的翻译器看到的是同一个端点。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from .i18n import tr
from .mt_services import ServiceTranslator, build_service
from .settings import FREE_ENGINES
from .translator import LLMTranslator, TranslatorConfig, TranslatorError

log = logging.getLogger("translator")

ORDER: tuple[str, ...] = FREE_ENGINES
FAILS_TO_SWITCH = 2
RETRY_AFTER_S = 180.0
#: 默认引擎可能已经把单句时限耗光了：备用至少再给这么久
BACKUP_BUDGET_S = 5.0


class Breaker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.fails = 0
        self.until = 0.0                # 这之前不碰默认引擎
        self.announced = False          # 「已改用备用」说过了没有

    def skip_primary(self) -> bool:
        return time.monotonic() < self.until

    def failed(self) -> bool:
        """记一次失败；返回现在是否该用备用。"""
        with self._lock:
            self.fails += 1
            if self.fails < FAILS_TO_SWITCH:
                return False
            self.until = time.monotonic() + RETRY_AFTER_S
            return True

    def succeeded(self) -> bool:
        """默认引擎好了；返回是否刚从备用切回来。"""
        with self._lock:
            recovered = self.announced
            self.reset()
            return recovered

    def announce(self) -> bool:
        with self._lock:
            first, self.announced = not self.announced, True
            return first


BREAKER = Breaker()


class FallbackTranslator(LLMTranslator):
    def __init__(self, config: TranslatorConfig, settings: Any) -> None:
        super().__init__(config)
        self._settings = settings
        self._backups: list[ServiceTranslator] | None = None
        self._backup_lock = threading.Lock()
        #: 边说边翻的半句时限很短，超时不能算默认引擎的错
        self.counts_failures = True
        #: 换备用 / 换回来时说一句给界面
        self.on_notice: Callable[[str], None] | None = None

    def _notice(self, message: str) -> None:
        log.warning("%s", message)
        if self.on_notice is not None:
            self.on_notice(message)

    def _primary_ok(self) -> None:
        if BREAKER.succeeded():
            self._notice(tr("默认翻译引擎恢复了"))

    def backups(self) -> list[ServiceTranslator]:
        with self._backup_lock:
            if self._backups is None:
                self._backups = []
                for name in ORDER:
                    mine = _copy(self._settings)
                    mine.engine = name
                    # 默认引擎不看源语言（扬声器通道可能填的是「我的语言」），备用让它自己认
                    mine.source_lang = "auto"
                    mine.timeout_s = min(float(mine.timeout_s), BACKUP_BUDGET_S)
                    self._backups.append(build_service(mine))
            return self._backups

    def _rescue(self, sentences: list[str]) -> list[tuple[str, str]] | None:
        deadline = max(self.deadline or 0.0, time.monotonic() + BACKUP_BUDGET_S)
        for backup in self.backups():
            if time.monotonic() >= deadline:
                break
            backup.deadline = deadline
            try:
                out = backup.translate_batch(sentences)
            except TranslatorError as exc:
                log.warning("备用引擎 %s 也没成功：%s", backup.label, str(exc)[:160])
                continue
            if not all(dst for _src, dst in out):
                continue
            self.last_latency = backup.last_latency
            if BREAKER.announce():
                self._notice(tr("默认翻译引擎连不上，先临时改用 {name}，过几分钟再试回来",
                                name=backup.label))
            return out
        return None

    def translate_window(self, sentence: str) -> tuple[str, str] | None:
        sentence = (sentence or "").strip()
        if not sentence or self._script_only(sentence) is not None:
            return super().translate_window(sentence)       # 本地就能办，不关端点的事
        if not BREAKER.skip_primary():
            got = super().translate_window(sentence)
            if got is not None or self.last_window_reason == "empty":
                if got is not None:
                    self._primary_ok()
                return got
            if not self.counts_failures or not BREAKER.failed():
                return None
        reason = self.last_window_reason
        out = self._rescue([sentence])
        self.last_window_reason = "" if out else (reason or "error")
        return out[0] if out else None

    def translate_batch(self, sentences: list[str]) -> list[tuple[str, str]]:
        clean = [s.strip() for s in sentences if s and s.strip()]
        if not clean or all(self._script_only(s) is not None for s in clean):
            return super().translate_batch(clean)
        error: TranslatorError | None = None
        if not BREAKER.skip_primary():
            try:
                out = super().translate_batch(clean)
            except TranslatorError as exc:
                if not self.counts_failures or not BREAKER.failed():
                    raise
                error = exc
            else:
                self._primary_ok()
                return out
        rescued = self._rescue(clean)
        if rescued is None:
            raise error or TranslatorError(tr("默认和备用翻译引擎都连不上"))
        return rescued

    def close(self) -> None:
        for backup in self._backups or []:
            backup.close()
        super().close()


def _copy(settings: Any) -> Any:
    import copy

    return copy.copy(settings)
