"""译文缓存：同一句话第二次出现时不再发请求。

为什么值得做：OCR 这条路会反复看到同一句界面文字（"确定""设置""Loading…"），
扬声器通道里的菜单提示也会重复。缓存命中直接把耗时从 300~400 毫秒压到微秒级，
而且省掉一次出网。

为什么不落盘：译文会随模型版本变化。把上一次运行（换了模型或量化档）的译文
翻出来复用，用户会以为是"模型质量变差"，而真正的原因是缓存陈旧。
所以缓存只在进程内有效，退出即清。

键里还要带输出风格：换了风格，同一句话要重新翻。

键里必须带目标语言：麦克风那条路翻成日语、扬声器通道那条路翻成中文，
同一句原文在两个方向上的译文完全不同。
"""

from __future__ import annotations

import threading
from collections import OrderedDict

DEFAULT_CAPACITY = 512


def normalize(text: str) -> str:
    """缓存键用的规范化：压掉多余空白，去掉首尾标点外的空格差异。"""
    return " ".join((text or "").split()).strip()


class TranslationCache:
    """最近最少使用（LRU）译文缓存。线程安全，读多写少。"""

    def __init__(self, capacity: int = DEFAULT_CAPACITY) -> None:
        self.capacity = max(0, int(capacity))
        self._data: OrderedDict[tuple[str, str, str], str] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, text: str, target: str, style: str = "") -> str | None:
        if self.capacity == 0:
            return None
        key = (normalize(text), (target or "").strip(), style or "")
        with self._lock:
            value = self._data.get(key)
            if value is None:
                self.misses += 1
                return None
            self._data.move_to_end(key)
            self.hits += 1
            return value

    def put(self, text: str, target: str, translated: str, style: str = "") -> None:
        if self.capacity == 0:
            return
        source = normalize(text)
        value = (translated or "").strip()
        if not source or not value:
            return
        key = (source, (target or "").strip(), style or "")
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self.capacity:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self.hits = 0
            self.misses = 0

    def snapshot(self) -> dict:
        with self._lock:
            total = self.hits + self.misses
            return {
                "size": len(self._data),
                "capacity": self.capacity,
                "hits": self.hits,
                "misses": self.misses,
                "hit_rate": round(self.hits / total, 3) if total else 0.0,
            }
