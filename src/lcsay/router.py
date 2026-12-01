"""通道 → 出口的分发。

一句话的出口由它来自哪一路决定：

- 麦克风（我说的话）：VRChat 气泡。别人要看见，所以要并条、要节流。
- 扬声器通道（对方说的话）：屏幕上的固定窗口。只给我自己看，
  所以不进气泡、不节流，也不进剪贴板。
- 屏幕文字（OCR）：同样只给我自己看。

这里只做"谁往哪送"这一件事，不碰文本内容。出口由界面注册进来
（`register("speaker", pin.append)`），引擎侧只管调 `deliver`。
没有注册出口时**静默丢弃并计数**，绝不抛异常 —— 出口是有可能被关掉的，
翻译链路不能因为它断掉。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

log = logging.getLogger("router")

#: 出口签名：`sink(text, meta)`。
Sink = Callable[[str, dict], None]


class ChannelRouter:
    def __init__(self) -> None:
        self._sinks: dict[str, list[Sink]] = {}
        self._lock = threading.Lock()
        self.delivered = 0
        self.dropped = 0
        self.last: dict[str, str] = {}

    # ---------- 注册 ----------
    def register(self, channel: str, sink: Sink) -> None:
        with self._lock:
            sinks = self._sinks.setdefault(channel, [])
            if sink not in sinks:
                sinks.append(sink)

    def unregister(self, channel: str, sink: Sink | None = None) -> None:
        with self._lock:
            if sink is None:
                self._sinks.pop(channel, None)
                return
            sinks = self._sinks.get(channel) or []
            # 用 == 而不是 is：出口常常是绑定方法，每次取属性都是一个新对象，
            # 按身份比较永远删不掉，窗口关了还会往一个死对象里投递。
            self._sinks[channel] = [item for item in sinks if item != sink]

    def has(self, channel: str) -> bool:
        with self._lock:
            return bool(self._sinks.get(channel))

    def channels(self) -> list[str]:
        with self._lock:
            return list(self._sinks)

    # ---------- 分发 ----------
    def deliver(self, channel: str, text: str, meta: dict | None = None) -> bool:
        """把一条译文送给该通道的所有出口。返回是否至少送出去一处。"""
        payload = (text or "").strip()
        if not payload:
            return False
        with self._lock:
            sinks = list(self._sinks.get(channel) or [])
        if not sinks:
            self.dropped += 1
            log.info("通道 %s 没有注册出口，丢弃一条（%d 字符）", channel, len(payload))
            return False
        ok = False
        for sink in sinks:
            try:
                sink(payload, dict(meta or {}))
                ok = True
            except Exception as exc:            # 出口炸了不能连累其他出口  # noqa: BLE001
                log.info("通道 %s 的出口失败：%s", channel, exc)
        if ok:
            self.delivered += 1
            self.last[channel] = payload
        else:
            self.dropped += 1
        return ok

    def snapshot(self) -> dict:
        with self._lock:
            channels = list(self._sinks)
        return {
            "channels": channels,
            "delivered": self.delivered,
            "dropped": self.dropped,
            "last": dict(self.last),
        }
