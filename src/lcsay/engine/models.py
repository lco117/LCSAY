"""识别模型与翻译器的加载、复用、释放。"""

from __future__ import annotations

import time
from typing import Any

from .. import asr_bench, gpulib, zhconv
from ..asr import EDGE, SENSEVOICE, asr_model_path, build_asr
from ..hotword_marks import hotword_spans
from ..mt_fallback import FallbackTranslator
from ..settings import CLOUD_ASR, parse_hotwords
from ..translator import build_translator
from ._base import EngineBase
from ._common import (
    PHASE_ERROR,
    PHASE_IDLE,
    PHASE_LOADING,
    PHASE_READY,
    PHASE_RECORDING,
    EngineError,
    _lifecycle,
    _urgent,
    log,
)


class ModelMixin(EngineBase):
    # ---------- 模型 ----------
    def get_translator(self, settings=None, purpose: str = ""):
        """按当前配置返回翻译器；端点没变就复用同一个（一条 keep-alive 池）。"""
        s = settings or self.settings()
        key = (s.engine, s.base_url, s.model, s.api_key, s.user_agent, s.source_lang,
               s.target_lang, float(s.timeout_s), bool(s.bili_mode), s.translate_proxy,
               s.deepl_api_key, s.google_api_key, s.microsoft_api_key, s.microsoft_region,
               s.mt_fallback_enabled, s.active_style, purpose)
        with self._load_lock:
            cached = self._translators.get(key)
            if cached is not None:
                if not purpose:
                    self._translator = cached
                    self._translator_key = key
                return cached
            if len(self._translators) >= 8:
                old_key, old = next(iter(self._translators.items()))
                self._translators.pop(old_key, None)
                try:
                    old.close()
                except Exception:  # noqa: BLE001
                    pass
            built = build_translator(s)
            if isinstance(built, FallbackTranslator):
                built.counts_failures = purpose != "partial"
                built.on_notice = lambda message: self.emit("info", {"message": message})
            self._translators[key] = built
            if not purpose:
                self._translator = built
                self._translator_key = key
            return built

    def load(self, warmup: bool = True) -> dict:
        """加载 ASR（约 0.7 s CPU / 2.9 s Vulkan）+ 预热翻译端点（约 0.3 s）。"""
        with self._loader_lock:
            return self._load(warmup)

    def benchmark(self) -> asr_bench.BenchResult:
        """测显卡和 CPU 哪个快。占着加载锁：这期间要加载模型的得等它跑完。"""
        from ..models import qwen3_path

        path = qwen3_path(self.settings().asr_model)
        if path is None:
            raise EngineError("找不到 Qwen3-ASR 模型，请先在「语音识别」页下载")
        if gpulib.restart_required():
            gpulib.activate()                  # 显卡库刚补下：就地注册 vulkan，不用重启
        usable, _note = gpulib.effective_backend("vulkan")
        backends = ("vulkan", "cpu") if usable == "vulkan" else ("cpu",)
        with self._loader_lock:
            return asr_bench.run(
                str(path), backends,
                progress=lambda name, done: self.emit("asr_bench_step",
                                                      {"backend": name, "seconds": done}))

    def _load(self, warmup: bool) -> dict:
        with self._load_lock:
            if self.asr is not None:
                return {"ok": True, "cached": True, **self.asr_info}
        s = self.settings()
        path = asr_model_path(s.asr_backend, s.asr_model)
        if path is None:
            self.phase = PHASE_ERROR
            self.last_error = "缺少 ASR 模型"
            local = "Cohere 2 Nano" if s.asr_model == "cohere-nano" else "Qwen3-ASR"
            name = {SENSEVOICE: "SenseVoice", EDGE: "Edge"}.get(s.asr_backend, local)
            raise EngineError(f"找不到 {name} 模型，请先在「语音识别」页下载")

        self.phase = PHASE_LOADING
        self.emit("state", self.state())
        t0 = time.time()
        # 热词表在**加载时**就带上：启动即生效，不用等用户去热词页点一下
        hotwords = parse_hotwords(s.hotwords) if s.hotword_enabled else []
        if s.asr_backend == "vulkan" and gpulib.restart_required():
            gpulib.activate()                  # 显卡库刚补下：就地注册 vulkan，不用重启
        backend, note = gpulib.effective_backend(s.asr_backend)
        if note:
            log.warning("本次用 cpu 识别（显卡加速库 %s）", note)
        asr: Any = None
        try:
            if backend == SENSEVOICE:
                from ..sensevoice import SenseVoiceASR

                asr = SenseVoiceASR(path, threads=int(getattr(s, "sensevoice_threads", 2) or 2))
            elif backend == EDGE:
                from ..edge_asr import EdgeASR, WebSocket

                # 每次建连接时现读代理开关：改了下一句就生效，不用重新加载
                asr = EdgeASR(language_of=self._source_lang_of,
                              connect=lambda url, headers: WebSocket(
                                  url, headers, proxy=self.settings().asr_proxy))
            elif backend in CLOUD_ASR:
                from .. import cloud_asr
                from ..edge_asr import WebSocket

                asr = cloud_asr.build(backend, self.settings, self._source_lang_of,
                                      lambda url, headers: WebSocket(
                                          url, headers, proxy=self.settings().asr_proxy))
            else:
                asr = build_asr(str(path), backend=backend, hotwords=hotwords,
                                language_of=self._source_lang_of)
                self._push_hotword_spans(asr, hotwords)
            warm = asr.warmup() if warmup else 0.0
        except Exception as exc:
            if asr is not None:
                asr.close()
            self.phase = PHASE_ERROR
            self.last_error = self.asr_error = (
                f"连不上 Edge 在线识别（微软语音服务）：{exc}" if backend == EDGE
                else f"连不上云端识别服务：{exc}" if backend in CLOUD_ASR
                else f"加载识别模型失败：{exc}")
            log.warning("%s", self.last_error, exc_info=True)
            self.emit("state", self.state())
            raise EngineError(self.last_error) from exc
        warm_translate = -1.0
        try:
            warm_translate = self.get_translator().warmup()
        except Exception as exc:  # noqa: BLE001
            log.info("翻译端点预热失败：%s", exc)
        self.asr_error = ""
        with self._load_lock:
            self.asr = asr
            self.asr_info = {
                "model": str(path),
                "backend": backend,
                "backend_note": note,
                "threads": int(getattr(s, "sensevoice_threads", 0) or 0)
                if backend == SENSEVOICE else 0,
                "load_s": round(asr.load_seconds, 2),
                "warmup_s": round(warm, 2),
                "translator_warmup_s": round(warm_translate, 3),
                "hotwords": len(asr.hotwords),
                "hotword_support": bool(getattr(asr, "supports_vocabulary", False)),
            }
        self.phase = PHASE_READY
        self.stats.record_model_load(backend, asr.load_seconds)
        log.info("识别引擎就绪：%s · %s · 加载 %.2fs", path.name, backend, asr.load_seconds)
        self.emit("state", self.state())
        return {"ok": True, **self.asr_info, "total_s": round(time.time() - t0, 2)}

    def _push_hotword_spans(self, asr: Any, terms: list[str]) -> None:
        """把用户确认过的口述热词时长范围交给识别器（没有这个能力的后端不管）。"""
        if not hasattr(asr, "set_hotword_spans"):
            return
        try:
            asr.set_hotword_spans(hotword_spans(self.journal.store, terms) if terms else {})
        except Exception as exc:  # noqa: BLE001 - 库打不开不该影响识别
            log.info("读取热词时长范围失败：%s", exc)

    def apply_hotwords(self, terms: list[str] | None = None) -> dict:
        """保存设置时把新词表推给已经加载的会话；没加载就等下次加载带上。

        实时字幕每一轮重解码都会读一次词表，所以这里换表是热生效的 ——
        用户改完热词，下一次开口就听的是新写法。
        """
        s = self.settings()
        if terms is None:
            terms = parse_hotwords(s.hotwords) if s.hotword_enabled else []
        asr = self.asr
        if asr is None:
            return {"ok": True, "loaded": False, "count": len(terms)}
        count = asr.set_hotwords(terms)
        self._push_hotword_spans(asr, terms)
        self.asr_info["hotwords"] = count
        self.asr_info["hotword_support"] = bool(getattr(asr, "supports_vocabulary", False))
        return {"ok": True, "loaded": True, "count": count,
                "supported": bool(getattr(asr, "supports_vocabulary", False))}

    def _stop_stream(self, stream: Any, wait: bool = True) -> None:
        """停一路实时识别。`wait=False`：最后一句不要了，在线识别当场放手；
        本机识别照样等手上这次解码做完，不然会话会在用着的时候被释放。"""
        if not wait and hasattr(stream, "abort"):
            stream.abort()
            return
        self._finishing.append(stream)
        try:
            stream.stop()
        finally:
            self._finishing.remove(stream)

    def _hurry(self) -> None:
        """让正等着在线识别最后一句的线程别等了。"""
        for stream in list(self._finishing):
            if hasattr(stream, "abort"):
                stream.abort()

    @_urgent
    def unload(self) -> None:
        """释放模型。凡是握着旧会话的东西（采集、字幕、识别队列）先停掉。"""
        if self._stream is not None or self.phase == PHASE_RECORDING:
            self.cancel()
        if self._speaker_stream is not None or self._speaker_rolling is not None:
            self.end_speaker(wait=False)
        self._caption.end(wait=False)
        shared, self._asr_queue = self._asr_queue, None
        if shared is not None:
            shared.stop()
        asr, self.asr = self.asr, None
        if asr is not None:
            try:
                asr.close()
            except Exception:  # noqa: BLE001
                pass
        self.phase = PHASE_IDLE

    @_lifecycle
    def unload_if_idle(self) -> bool:
        """闲着才卸模型。在生命周期锁里再查一遍：刚好按下热键的话不能把录音掐掉。"""
        # 麦克风打不开之后一直停在「出错」，模型还在，照样算闲着
        if (self.asr is None or self.phase not in (PHASE_IDLE, PHASE_READY, PHASE_ERROR)
                or self._speaker_stream is not None or self._speaker_rolling is not None):
            return False
        self.unload()
        return True

    def _source_lang_of(self, channel: str = "mic") -> str:
        """这一路说的是什么语言（Edge 在线识别要明说，不会自动判）。"""
        key = "speaker_source_lang" if channel == "speaker" else "source_lang"
        return str(getattr(self.settings(), key, "") or "zh")

    def _recognized(self, text: str, channel: str = "mic") -> str:
        """识别出来的原文按这一路的源语言整理（繁体在这里转）。"""
        key = {"speaker": "speaker_source_lang", "ocr": "ocr_source_lang"}.get(
            channel, "source_lang")
        return zhconv.for_recognized(text, str(getattr(self.settings(), key, "") or ""))
