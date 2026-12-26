"""实时字幕服务。"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

import numpy as np

from ._common import log, new_stream, rolling_config

if TYPE_CHECKING:
    from . import Engine

#: 说够这么久才听语气。不到一秒的短句，断句模型判断得和瞎猜一样（用 82 分钟麦克风录音量的）
TURN_FROM_MS = 1000.0


class CaptionService:
    """实时字幕：滚动窗口重解码，把「已经稳定」和「还在猜」分开。

    只在 `asr_backend=vulkan` 时跟得上（3 s 窗口 106 ms）；cpu 下自动放宽到 900 ms
    一轮，能用但很钝。解码和正式识别共用同一个会话，抢不到锁的轮次直接跳过。

    句子边界不是热键给的：热键只管一次「说话」的开头和结尾（RegisterHotKey 只有
    按下、没有抬起）。一句什么时候定稿投给翻译，只看连续静音达到
    `caption_min_silence_ms`（默认 500 ms）—— 达标那一轮先补一次解码再 finalize，
    否则发出去的是上一个 step 的旧假设（残句）。开着「听语气判断说完了没有」时，
    达标后再听一下语气，像是还没说完就接着等，最多等到 `caption_turn_wait_s`。
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._rolling: Any = None          # RollingStreamASR，或 Edge 的 EdgeStream
        self.active = False
        self.stable = ""
        self.tentative = ""
        self.finals: list[str] = []
        self.deliver = True        # 定稿是否投递翻译（vad 模式由 VAD 段负责，这里只显示）
        self.show = True           # False：只为流式后端识别，字幕本身关着、不往界面推
        self._lock = threading.Lock()

    def begin(self, deliver: bool = True, show: bool = True) -> dict:
        s = self._engine.settings()
        asr = self._engine.asr
        if asr is None:
            return {"ok": False, "reason": "识别引擎未加载"}
        config = rolling_config(s, str(self._engine.asr_info.get("backend") or ""))
        config.hold_ms, config.hold_from_ms = s.caption_turn_wait_s * 1000.0, TURN_FROM_MS
        step = config.step_ms
        # stop 会等识别线程送出最后一句，回调也要取这把锁。
        if self._rolling is not None:
            self.end()
        self.deliver = bool(deliver)
        self.show = bool(show)
        with self._lock:
            rolling = new_stream(asr, config, channel="mic")
            rolling.on_partial = self._on_partial
            rolling.on_final = lambda text, r=rolling: self._on_final(text, r.final_audio)
            if self._engine.asr_info.get("native_streaming"):
                rolling.on_empty = self._engine._dictation.reset_sentence
            if hasattr(rolling, "on_error"):
                rolling.on_error = lambda message: self._engine.emit(
                    "error", {"message": message})
            rolling.start()
            self._rolling = rolling
            self.active = True
            self.stable = self.tentative = ""
            self.finals = []
        if s.caption_turn_end:                  # 头一次要读模型，别占着按热键的那一下
            threading.Thread(target=self.sync_turn_end, name="turn-end-load", daemon=True).start()
        return {"ok": True, "step_ms": step}

    def sync_turn_end(self) -> None:
        """按现在的设置给正在录的这一路装上或撤掉「听语气判断说完了没有」。"""
        rolling = self._rolling
        if rolling is None or not hasattr(rolling, "turn_end"):     # Edge 由服务器断句，用不上
            return
        s = self._engine.settings()
        rolling.cfg.hold_ms = s.caption_turn_wait_s * 1000.0
        rolling.turn_end = self._engine.turn_judge() if s.caption_turn_end else None

    def _on_partial(self, stable: str, tentative: str) -> None:
        stable, tentative = self._engine._recognized(stable), self._engine._recognized(tentative)
        self.stable, self.tentative = stable, tentative
        self._engine.paste_ahead(stable)
        self._engine.show_live_asr(stable + tentative)
        self._engine.offer_partial("mic", stable, tentative)
        if self.show:
            self._engine.emit("caption", {"stable": stable, "tentative": tentative,
                                          "final": False})

    def _on_final(self, text: str, audio: np.ndarray | None = None) -> None:
        self._engine.finish_partial("mic")
        text = self._engine._recognized((text or "").strip())
        self.stable, self.tentative = text, ""
        if text:
            with self._lock:
                self.finals.append(text)
        if self.show:
            self._engine.emit("caption", {"stable": text, "tentative": "", "final": True})
        if text:
            # 插件听的是 asr 事件；字幕定稿这条路径以前不发，插件就听不到按住说话的内容
            self._engine.emit("asr", {"text": text, "channel": "mic"})
        if text and self.deliver:
            rolling = self._rolling
            stt_ms = float(getattr(rolling, "last_infer_ms", 0.0) or 0.0)
            self._engine.feed_sentence(text, stt_ms or None,
                                       **self._engine._record("mic", text, audio))

    def feed(self, pcm: np.ndarray) -> None:
        rolling = self._rolling
        if rolling is not None and pcm is not None and len(pcm):
            rolling.feed(pcm)

    def end(self, *, cancel: bool = False) -> list[str]:
        with self._lock:
            rolling, self._rolling = self._rolling, None
            self.active = False
        if rolling is not None:
            if cancel and hasattr(rolling, "cancel"):
                rolling.cancel()
            else:
                rolling.stop()      # 正常停止要把最后半句送出
            log.info("实时字幕结束：%d 次识别调用，跳过 %d 轮，停顿省掉 %d 轮，窗口强切 %d 次，"
                     "识别累计 %.1f s", rolling.passes, rolling.skipped, rolling.idle_skips,
                     rolling.forced_final, rolling.infer_total)
            if getattr(rolling, "turn_end", None) is not None:
                log.info("断句模型：%d 次停顿判为还没说完", rolling.holds)
        with self._lock:
            return list(self.finals)
