"""不开麦的用法：打字、纯文本、WAV 文件、预览。"""

from __future__ import annotations

import copy

import numpy as np

from .. import romanize
from ..audio import (
    resample,
)
from ..chunking import build_messages, split_for_translation
from ._base import EngineBase
from ._common import EngineError


class OfflineMixin(EngineBase):
    # ---------- 打字说话 ----------
    def say_text(self, text: str, raw: bool = False) -> dict:
        """打的字和说出来的一句走同一条路（翻译、气泡、朗读、历史），只是不用识别。

        `raw`：不翻译，写什么发什么，也不拆句。
        """
        text = (text or "").strip()
        sentences = ([text] if text else []) if raw else split_for_translation(text)
        if not sentences:
            return {"ok": False, "sentences": 0}
        self._typing_box = False                # 打完了：「正在输入」亮到这句发出去为止
        self._ensure_channel_queue()
        extra = self._record("mic", text, None)
        meta = dict(extra.get("meta") or {}, typed=True, **({"raw": True} if raw else {}))
        for sentence in sentences:
            self.feed_sentence(sentence, meta=meta)
        return {"ok": True, "sentences": len(sentences)}

    # ---------- 离线用法（CLI / 自检 / 文件翻译） ----------
    def translate_text(self, text: str, target: str | None = None) -> list[dict]:
        """纯文本翻译（数组路）：不开麦、不走队列，用于测试与批处理。"""
        sentences = split_for_translation(text)
        if not sentences:
            return []
        translator = self.get_translator(self._variant(target))
        pairs = translator.translate_batch(sentences)
        return [{"src": src, "dst": dst} for src, dst in pairs]

    def translate_wav(self, path: str, target: str | None = None) -> dict:
        """把一个 16 kHz 单声道 WAV（其它格式先转）走完整链路并返回译文。"""
        import wave

        with wave.open(str(path), "rb") as wav:
            channels = wav.getnchannels()
            width = wav.getsampwidth()
            rate = wav.getframerate()
            frames = wav.readframes(wav.getnframes())
        if width != 2:
            raise EngineError("只支持 16-bit PCM 的 WAV；其它格式请先转成 16-bit 单声道")
        pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        if channels > 1:
            pcm = pcm.reshape(-1, channels).mean(axis=1)
        if rate != 16000:
            pcm = resample(pcm, rate, 16000)

        if self.asr is None:
            self.load()
        try:
            from ..vad import trim_silence

            trimmed = trim_silence(self._ensure_vad(), pcm)
            if len(trimmed) >= 1600:
                pcm = trimmed
        except Exception:  # noqa: BLE001
            pass
        result = self.asr.transcribe(pcm)
        text = self._recognized((result.text or "").strip())
        pairs = self.translate_text(text, target) if text else []
        return {
            "text": text,
            "pairs": pairs,
            "audio_s": round(result.audio_seconds, 2),
            "infer_s": round(result.infer_seconds, 2),
            "rtf": round(result.rtf, 3),
        }

    def _variant(self, target: str | None):
        s = self.settings()
        if not target or target == s.target_lang:
            return s
        changed = copy.copy(s)
        changed.target_lang = target
        return changed

    def preview_messages(self, pairs: list[tuple[str, str]]) -> list[str]:
        """格式化预览：GUI 与 CLI 都要，放在这里免得两边各写一遍。"""
        s = self.settings()
        flipped = bool(getattr(s, "source_first", False))
        limit = max(10, int(s.chunk_limit))
        return [m.text for m in build_messages(pairs, limit=limit,
                                               show_source=bool(s.show_source),
                                               separator=s.separator,
                                               romanize=romanize.for_channel(s, "mic"),
                                               source_romanize=romanize.for_spoken(s),
                                               source_first=flipped)]
