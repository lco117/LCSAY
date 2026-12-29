"""音频 → 原文 → 翻译队列，两条通道共用。"""

from __future__ import annotations

import time

import numpy as np

from ..asr import on_channel
from ..asr_queue import AsrQueue
from ..chunking import split_for_translation
from ._base import EngineBase
from ._common import REDECODE_TRIES, REDECODE_WAIT_S, log, streaming_only


class SentenceMixin(EngineBase):
    def _ensure_vad(self):
        if self._vad_model is None:
            from ..vad import SileroVadModel, default_model_path

            self._vad_model = SileroVadModel(default_model_path())
        return self._vad_model

    def _ensure_channel_queue(self) -> None:
        """非麦克风通道用到翻译时，按需把逐句同传的队列拉起来。

        只启动一次：已经在跑（麦克风正在录）就直接返回，不重置它——重置会清掉
        这次会话里已经发出去的句子，控制页那本账会少几条。
        """
        self.ensure_local_model()
        try:
            if not self._incr.active:
                self._incr.begin()
        except Exception as exc:                # noqa: BLE001
            log.info("启动通道翻译队列失败：%s", exc)

    def _ensure_asr_queue(self) -> AsrQueue:
        """共享识别队列（两条通道都往这里投）。"""
        if self._asr_queue is None or not self._asr_queue.running:
            self._asr_queue = AsrQueue(self.asr, self._on_asr_result, max_pending=4)
            self._asr_queue.start()
        return self._asr_queue

    def _on_asr_result(self, channel: str, job, result) -> None:
        """识别队列的回调：一段音频的识别结果 → 一句原文 → 翻译队列。"""
        text = self._recognized((result.text or "").strip(), channel)
        if not text:
            return
        infer_ms = round(float(getattr(result, "infer_seconds", 0.0)) * 1000)
        self.emit("asr", {"text": text, "channel": channel,
                          "audio_s": round(float(getattr(result, "audio_seconds", 0.0)), 2),
                          "infer_ms": infer_ms})
        sentences = split_for_translation(text)
        per_sentence = infer_ms / max(1, len(sentences))
        extra = self._record(channel, text, getattr(job, "pcm", None),
                             time.time() - float(getattr(job, "at", 0.0) or time.time()))
        line = extra.get("meta", {}).get("line", 0)
        spoken_lang = getattr(result, "language", None)
        if channel != "mic" and isinstance(spoken_lang, str) and spoken_lang:
            extra = {"meta": dict(extra.get("meta") or {}, heard=spoken_lang)}
        if channel == "speaker":
            self.follow_language(text, spoken_lang if isinstance(spoken_lang, str) else "")
        heard = getattr(job, "meta", None) or {}        # 切句时收好的方位和名牌
        for sentence in sentences:
            if channel == "speaker":
                self.emit("speaker_source", {"text": sentence, "line": line})
                self._emit_final_spatial(heard.get("spot"), line, sentence)
            self.feed_sentence(sentence, per_sentence, channel=channel, **extra)
        if channel == "speaker" and sentences:
            only = heard.get("only", "")
            if not only:
                self.mark_overlap(sentences[0], getattr(job, "pcm", None), line)
            if heard.get("tags") is not None and (self.settings().spatial_read_name or only):
                self._names.finish(line, text if line else sentences[0], sentence=heard["tags"],
                                   only=only)

    def _drain_asr_queue(self, timeout: float = 10.0) -> None:
        """等共享队列把手上和排队的都做完（收尾用）。"""
        shared = self._asr_queue
        if shared is None:
            return
        deadline = time.time() + max(0.5, timeout)
        while time.time() < deadline:
            snap = shared.snapshot()
            if snap["pending"] == 0 and not snap["busy"]:
                return
            time.sleep(0.05)

    def _feed_from_audio(self, pcm: np.ndarray) -> None:
        """一段音频 → 一句原文 → 翻译队列。"""
        asr = self.asr
        if asr is None:
            return
        trimmed = pcm
        try:
            from ..vad import trim_silence

            trimmed = trim_silence(self._ensure_vad(), pcm)
        except Exception:  # noqa: BLE001
            trimmed = pcm
        if len(trimmed) < 1600:      # < 0.1 s，不值得识别
            return
        result = asr.transcribe(trimmed)
        text = self._recognized((result.text or "").strip())
        if not text:
            return
        self.emit("asr", {"text": text, "audio_s": round(result.audio_seconds, 2),
                          "infer_ms": round(result.infer_seconds * 1000)})
        sentences = split_for_translation(text)
        per_sentence = (result.infer_seconds * 1000 / max(1, len(sentences)))
        extra = self._record("mic", text, trimmed, result.infer_seconds)
        for sentence in sentences:
            self.feed_sentence(sentence, per_sentence, **extra)

    def _record(self, channel: str, text: str, audio: np.ndarray | None,
                ago: float = 0.0) -> dict:
        """把一句记进会话历史。返回要随 `feed_sentence` 带上的参数（没记就是空的）。
        `ago`：这句是几秒前说完的（等静音、识别花的时间），历史里记的是真正说话的时刻。"""
        if channel not in ("mic", "speaker"):
            return {}
        line = self.journal.line(channel, text, audio, ago)
        return {} if line is None else {"meta": {"line": line}}

    def _redecode(self, pcm: np.ndarray) -> str:
        """给切出来的一小段补文字。抢不到会话就等，绝不挡住实时出字。"""
        for _ in range(REDECODE_TRIES):
            asr = self.asr
            if asr is None:
                return ""
            asr = on_channel(asr, "speaker")
            probe = getattr(asr, "try_transcribe", None)
            try:
                result = probe(pcm) if callable(probe) else asr.transcribe(pcm)
            except Exception as exc:  # noqa: BLE001
                log.info("重识别切出段失败：%s", exc)
                return ""
            if result is not None:
                return self._recognized((result.text or "").strip(), "speaker")
            time.sleep(REDECODE_WAIT_S)
        return ""

    def paste_ahead(self, stable: str) -> None:
        """当语音输入法用：这一句还没说完，已经定下来的字先贴出去。

        Edge 没说完的字不带标点、英文全是小写，先贴出去就补不回来了：它还是等一句说完。
        """
        if self.settings().dictation_paste and not streaming_only(self.asr):
            self._dictation.follow(stable)

    def feed_sentence(self, sentence: str, stt_ms: float | None = None,
                      channel: str = "mic", meta: dict | None = None,
                      more: bool = False) -> None:
        """一句原文进翻译队列（字幕定稿与整段兜底都走这里）。

        stt_ms 会跟着这句一路走到发布回调，界面上作为「STT」列显示。
        meta 是额外要跟着这句走到出口的字段（例如图像识别的本次令牌 token）。
        more：说得太长从中间切开的前半截，后半截马上接着来。
        """
        sentence = (sentence or "").strip()
        if not sentence:
            return
        # 所有「ASR 出字」的路径都汇到这里（字幕定稿、VAD 段识别、整段兜底），
        # 所以点亮 typing 只需要一处。扬声器通道不进气泡，也就不该点亮它。
        if channel == "mic":
            self._typing(True)
            if not (meta or {}).get("typed"):
                if self.settings().dictation_paste:
                    self._dictation.put(sentence, more)
                else:
                    self._dictation.forget()    # 说到一半关掉的：贴了半句也不用再接着贴
        else:
            # 麦克风以外两路不经过 begin()：以前翻译队列只在录音开始时才建，
            # 于是「没在说话时按图像识别」这一句直接掉进 incr.feed 的
            # `if not self.active: return`，既不翻译也不进统计。
            self._ensure_channel_queue()
        extra = dict(meta or {})
        if stt_ms:
            extra["stt_ms"] = round(stt_ms)
        item_meta = extra or None
        try:
            try:
                self._incr.feed(sentence, item_meta, channel=channel)
            except TypeError:
                # 外部注入的简化实现（测试、CLI）可能只接受两个参数
                self._incr.feed(sentence, item_meta)
        except Exception as exc:  # noqa: BLE001
            log.info("投递翻译失败：%s", exc)
