"""多久没出新字了：悬浮条据此收起来，语音输入据此停止录音。"""

from __future__ import annotations


class NewText:
    """记着最后一次出新字的时刻。时刻都由调用的人给（单调时钟的秒数）。

    看的是字有没有多出来，不是「识别有没有结果」：旁边有杂音时，同一段话每秒会被重新认出来
    两三次，那不算又说话了。标点来回变、识别暂时退回去几个字也不算。
    """

    def __init__(self, now: float) -> None:
        self.restart(now)

    def restart(self, now: float) -> None:
        """从现在起重新计时。"""
        self._at = now
        self._last = ""

    def put(self, text: str, now: float, final: bool = False) -> bool:
        """识别给了这些字，返回里面有没有新的。`final`：这一句说完了，下一句从头比。"""
        words = "".join(ch for ch in text if ch.isalnum())
        fresh = bool(words) and not self._last.startswith(words)
        if fresh:
            self._at, self._last = now, words
        if final:
            self._last = ""
        return fresh

    def quiet_for(self, now: float) -> float:
        return now - self._at
