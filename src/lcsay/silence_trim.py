"""空段丢弃：录音开着但没人说话时，把那段静音从缓冲里丢掉。

和「静音自动收尾」不是同一件事，别混：

- 静音自动收尾 → 静音够久就**结束**这一段录音（后面还有 ASR、翻译、投递）
- 空段丢弃（本模块）→ 只把静音从缓冲里**删掉**：录音继续、热键状态不变、
  不投递、也不跑 ASR

为什么需要后者：热键是「按一下开始、再按一下结束」，忘了按第二下时录音会一直跑，
缓冲一直涨，等你想起来再按，进去的是一段十几分钟的垃圾音频。OpenLess 在同样的
位置做的是 Cancel（结束会话并丢弃），但本项目的录音会话上挂着实时字幕与逐句同传，
结束会话会把它们一起收掉 —— 所以这里只裁音频，不动会话。

判定沿用 openless-core/src/silence_auto_stop.rs 的口径（与 translate01 的
`src/silence_trim.py` 是同一份实现，两边各自独立维护）：
- 连续 min_speech_blocks 块 RMS ≥ speech_rms 才算「说过话」（单块爆音不算，
  否则拍一下桌子就把整段裁了）
- 以「最后一次说上话的时刻」为基准，静音攒够 trim_after_s 秒就裁
- 裁剪时保留最后 keep_blocks 块：音频回调是 64 ms 一块，留 384 ms 尾巴才不会
  把刚要出口的第一个字切掉

从未说过话时，等价于「整段静音裁掉」，也就是需求里那句「全程没说过话 5 s → 丢，
不跑 ASR、不投递」；说过话之后的长停顿同样按这条裁，但已经说过的那部分
一个采样都不会丢。
"""

from __future__ import annotations

import time

DEFAULT_TRIM_AFTER_S = 5.0
# 正常说话 RMS 约 0.01~0.05（-40~-26 dBFS）；0.008（-42 dBFS）在板载阵列麦上
# 是「安静房间的底噪之上、正常说话之下」，比 OpenLess 那个归一化后的 0.02 保守。
DEFAULT_SPEECH_RMS = 0.008
DEFAULT_MIN_SPEECH_BLOCKS = 3
# 回调块是 64 ms（blocksize_16k=1024 / 16000），6 块 = 384 ms
DEFAULT_KEEP_BLOCKS = 6

VOICED = "voiced"
TRIM = "trim"


class SilenceTrimmer:
    """只看 RMS 与时间，不碰音频、不碰线程 —— 裁剪动作由调用方做。"""

    def __init__(
        self,
        trim_after_s: float = DEFAULT_TRIM_AFTER_S,
        *,
        speech_rms: float = DEFAULT_SPEECH_RMS,
        min_speech_blocks: int = DEFAULT_MIN_SPEECH_BLOCKS,
        keep_blocks: int = DEFAULT_KEEP_BLOCKS,
        started_at: float | None = None,
    ) -> None:
        self.trim_after_s = float(trim_after_s)
        self.speech_rms = float(speech_rms)
        self.min_speech_blocks = max(1, int(min_speech_blocks))
        self.keep_blocks = max(0, int(keep_blocks))
        self.speech_seen = False
        self._consecutive = 0
        self._started = time.monotonic() if started_at is None else float(started_at)
        # 上一次「说上话」或「裁过」的时刻；两者任一都让静音计时重新开始
        self._last_action = self._started

    def feed(self, rms: float, now: float | None = None) -> str | None:
        """喂一块的 RMS，返回 VOICED / TRIM / None。

        VOICED —— 这一块确认了「有人在说话」，调用方应把「有声截止位置」推到当前块；
        TRIM   —— 该裁了，调用方把缓冲裁到「有声截止位置 + 少量尾巴」。
        """
        now = time.monotonic() if now is None else float(now)
        if rms >= self.speech_rms:
            self._consecutive += 1
            if self._consecutive >= self.min_speech_blocks:
                self.speech_seen = True
                self._last_action = now
                return VOICED
            return None

        self._consecutive = 0
        if self.trim_after_s <= 0:
            return None
        if now - self._last_action >= self.trim_after_s:
            self._last_action = now
            return TRIM
        return None

    def silent_for(self, now: float | None = None) -> float:
        """当前已经连续静音多久（秒），只给状态显示用。"""
        now = time.monotonic() if now is None else float(now)
        return max(0.0, now - self._last_action)


def trim_buffer(chunks: list, voiced_upto: int, keep_blocks: int) -> tuple[list, int]:
    """把「有声截止位置」之后的静音丢掉，保留最后 keep_blocks 块做尾巴。

    返回 (新缓冲, 丢掉的块数)。整段替换成新列表，不做原地删 —— 调用方在音频
    回调线程里，拿不到录音的锁（`stop()` 持锁时会等回调返回，互等就死锁），
    只能靠一次性引用赋值保证不会读到半截列表。
    """
    total = len(chunks)
    tail_start = max(voiced_upto, total - max(0, int(keep_blocks)))
    dropped = tail_start - voiced_upto
    if dropped <= 0:
        return chunks, 0
    return chunks[:voiced_upto] + chunks[tail_start:], dropped
