"""按指定的语言对翻译一段文字：语言由调用方给，其余沿用用户的翻译设置。

本机接口和插件共用。会阻塞（联网），在后台线程里调。
"""

from __future__ import annotations

import copy
import threading
from collections.abc import Callable
from typing import Any

from .settings import LANG_NAMES
from .translator import Translator, build_translator

#: 这些设置变了，缓存着的翻译器就得重建
TRANSLATOR_KEYS = ("engine", "base_url", "model", "api_key", "deepl_api_key", "google_api_key",
                   "microsoft_api_key", "microsoft_region",
                   "user_agent", "timeout_s", "translate_proxy", "active_style", "bili_mode")


class PairTranslator:
    """语言代码不认识抛 ValueError，没翻出来抛 RuntimeError。"""

    def __init__(self, settings: Callable[[], Any]) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._cache: dict[tuple, Translator] = {}

    def __call__(self, text: str, source: str, target: str) -> str:
        if target not in LANG_NAMES or (source != "auto" and source not in LANG_NAMES):
            raise ValueError("unsupported language")
        translator = self._get(source, target)
        out = []
        for line in text.split("\n"):
            if not line.strip():
                out.append("")
                continue
            pair = translator.translate_window(line)
            if pair is None:
                raise RuntimeError(translator.last_window_reason or "failed")
            out.append(pair[1])
        return "\n".join(out)

    def _get(self, source: str, target: str) -> Translator:
        settings = self._settings()
        key = (source, target, *(str(getattr(settings, k, "")) for k in TRANSLATOR_KEYS))
        with self._lock:
            found = self._cache.get(key)
            if found is None:
                if len(self._cache) >= 4:       # 语言对不多；超了就丢最早建的
                    self._cache.pop(next(iter(self._cache))).close()
                mine = copy.copy(settings)
                mine.source_lang, mine.target_lang = source, target
                found = self._cache[key] = build_translator(mine)
            return found

    def close(self) -> None:
        with self._lock:
            cache, self._cache = self._cache, {}
        for translator in cache.values():
            translator.close()
